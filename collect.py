"""
Clash Royale battle collector.

Fetches the player's last 25 battles from the official Clash Royale API
(through the RoyaleAPI proxy, so it works from GitHub Actions),
and appends only NEW battles to:
  - data/battles_raw.jsonl  (full raw JSON, one battle per line - nothing lost)
  - data/battles.csv        (flat table, one row per battle - easy to analyze)
It also saves a daily snapshot of the player profile to data/player_snapshots.jsonl.

Uses only the Python standard library (no pip install needed).
"""

import csv
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

PLAYER_TAG = "#200JVQYP9G"
BASE_URL = "https://proxy.royaleapi.dev/v1"

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
RAW_FILE = os.path.join(DATA_DIR, "battles_raw.jsonl")
CSV_FILE = os.path.join(DATA_DIR, "battles.csv")
SNAPSHOT_FILE = os.path.join(DATA_DIR, "player_snapshots.jsonl")

CSV_COLUMNS = [
    "battle_id", "battle_time", "type", "game_mode", "arena", "is_ladder_tournament",
    "result", "my_crowns", "opp_crowns",
    "my_starting_trophies", "my_trophy_change",
    "my_king_tower_hp", "my_princess_towers_hp", "my_elixir_leaked",
    "my_deck", "my_avg_card_level", "my_avg_elixir",
    "opp_tag", "opp_name", "opp_starting_trophies", "opp_clan",
    "opp_king_tower_hp", "opp_princess_towers_hp", "opp_elixir_leaked",
    "opp_deck", "opp_avg_card_level", "opp_avg_elixir",
    "level_diff", "num_players_per_side",
]


def api_get(path):
    token = os.environ.get("CR_API_TOKEN")
    if not token:
        sys.exit("ERROR: CR_API_TOKEN environment variable is not set.")
    req = urllib.request.Request(
        BASE_URL + path,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        sys.exit(f"API error {e.code}: {body}")


def tag_path(tag):
    return urllib.parse.quote(tag, safe="")  # '#' -> '%23'


def battle_id(b):
    """Unique id for a battle: time + sorted tags of everyone in it."""
    tags = sorted(p.get("tag", "") for p in b.get("team", []) + b.get("opponent", []))
    return b.get("battleTime", "") + "_" + "_".join(tags)


def card_display_level(card):
    # API levels are relative; convert to the in-game level (max = 16 in current game).
    # Stored as raw too, so this can be fixed later if the game changes.
    lvl, max_lvl = card.get("level"), card.get("maxLevel")
    if lvl is None or max_lvl is None:
        return None
    return lvl + (16 - max_lvl)


def side_stats(players):
    """Combine stats for one side (1 player in 1v1, 2 in 2v2)."""
    cards = [c for p in players for c in p.get("cards", [])]
    levels = [card_display_level(c) for c in cards if card_display_level(c) is not None]
    elixirs = [c["elixirCost"] for c in cards if c.get("elixirCost") is not None]
    p0 = players[0] if players else {}
    return {
        "crowns": p0.get("crowns"),
        "starting_trophies": p0.get("startingTrophies"),
        "trophy_change": p0.get("trophyChange"),
        "king_tower_hp": p0.get("kingTowerHitPoints"),
        "princess_towers_hp": "|".join(str(x) for x in p0.get("princessTowersHitPoints") or []),
        "elixir_leaked": p0.get("elixirLeaked"),
        "deck": "|".join(sorted(c.get("name", "") for c in cards)),
        "avg_card_level": round(sum(levels) / len(levels), 2) if levels else None,
        "avg_elixir": round(sum(elixirs) / len(elixirs), 2) if elixirs else None,
        "tag": p0.get("tag"),
        "name": p0.get("name"),
        "clan": (p0.get("clan") or {}).get("name"),
    }


def flatten(b):
    me = side_stats(b.get("team", []))
    opp = side_stats(b.get("opponent", []))
    if me["crowns"] is None or opp["crowns"] is None:
        result = None
    elif me["crowns"] > opp["crowns"]:
        result = "win"
    elif me["crowns"] < opp["crowns"]:
        result = "loss"
    else:
        result = "draw"
    level_diff = (
        round(me["avg_card_level"] - opp["avg_card_level"], 2)
        if me["avg_card_level"] is not None and opp["avg_card_level"] is not None
        else None
    )
    return {
        "battle_id": battle_id(b),
        "battle_time": b.get("battleTime"),
        "type": b.get("type"),
        "game_mode": (b.get("gameMode") or {}).get("name"),
        "arena": (b.get("arena") or {}).get("name"),
        "is_ladder_tournament": b.get("isLadderTournament"),
        "result": result,
        "my_crowns": me["crowns"],
        "opp_crowns": opp["crowns"],
        "my_starting_trophies": me["starting_trophies"],
        "my_trophy_change": me["trophy_change"],
        "my_king_tower_hp": me["king_tower_hp"],
        "my_princess_towers_hp": me["princess_towers_hp"],
        "my_elixir_leaked": me["elixir_leaked"],
        "my_deck": me["deck"],
        "my_avg_card_level": me["avg_card_level"],
        "my_avg_elixir": me["avg_elixir"],
        "opp_tag": opp["tag"],
        "opp_name": opp["name"],
        "opp_starting_trophies": opp["starting_trophies"],
        "opp_clan": opp["clan"],
        "opp_king_tower_hp": opp["king_tower_hp"],
        "opp_princess_towers_hp": opp["princess_towers_hp"],
        "opp_elixir_leaked": opp["elixir_leaked"],
        "opp_deck": opp["deck"],
        "opp_avg_card_level": opp["avg_card_level"],
        "opp_avg_elixir": opp["avg_elixir"],
        "level_diff": level_diff,
        "num_players_per_side": len(b.get("team", [])),
    }


def load_existing_ids():
    ids = set()
    if os.path.exists(RAW_FILE):
        with open(RAW_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    ids.add(battle_id(json.loads(line)))
    return ids


def save_battles(battles):
    os.makedirs(DATA_DIR, exist_ok=True)
    existing = load_existing_ids()
    # API returns newest first; store oldest first so files stay chronological
    new = [b for b in reversed(battles) if battle_id(b) not in existing]

    with open(RAW_FILE, "a", encoding="utf-8") as f:
        for b in new:
            f.write(json.dumps(b, ensure_ascii=False) + "\n")

    write_header = not os.path.exists(CSV_FILE)
    with open(CSV_FILE, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        if write_header:
            w.writeheader()
        for b in new:
            w.writerow(flatten(b))
    return len(new)


def save_daily_snapshot(profile):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if os.path.exists(SNAPSHOT_FILE):
        with open(SNAPSHOT_FILE, encoding="utf-8") as f:
            for line in f:
                if line.strip() and json.loads(line).get("snapshot_date") == today:
                    return False  # already saved today
    profile["snapshot_date"] = today
    with open(SNAPSHOT_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(profile, ensure_ascii=False) + "\n")
    return True


def main():
    tag = tag_path(PLAYER_TAG)
    battles = api_get(f"/players/{tag}/battlelog")
    n_new = save_battles(battles)
    print(f"Fetched {len(battles)} battles, {n_new} new.")

    profile = api_get(f"/players/{tag}")
    if save_daily_snapshot(profile):
        print("Saved today's profile snapshot.")


if __name__ == "__main__":
    main()
