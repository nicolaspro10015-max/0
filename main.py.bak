# main.py
# -*- coding: utf-8 -*-
import argparse
import logging
import os
import sys
import time
import json
from typing import List, Dict, Any

from logger_config import configure_logging

configure_logging()
logger = logging.getLogger("dota_finder")

from historical_db import (
    create_db,
    fetch_matches_for_team,
    update_db_with_matches_parallel,
    init_clients,
    get_client,
    DB_PATH,
)

# --- Top teams selection and caching ---
TOP_TEAMS_CACHE = os.path.join("data", "top_teams_cache.json")
TOP_TEAMS_TTL = 60 * 60  # 1 hour

def _load_cache(path: str):
    try:
        if not os.path.exists(path):
            return None
        mtime = os.path.getmtime(path)
        if time.time() - mtime > TOP_TEAMS_TTL:
            return None
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None

def _save_cache(path: str, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception:
        pass

def get_pro_teams(top_n: int = 100, min_matches: int = 1) -> List[Dict[str, Any]]:
    """
    Возвращает топ_n команд по рейтингу, исключая команды с matches_count < min_matches.
    Кеширует результат в файле на TOP_TEAMS_TTL.
    """
    cached = _load_cache(TOP_TEAMS_CACHE)
    if cached and isinstance(cached, list) and len(cached) >= top_n:
        return cached[:top_n]

    init_clients(parallel_first=False)
    client = get_client()
    try:
        teams = client.get("teams", use_cache=True) or []
    except Exception:
        logger.exception("Failed to fetch teams from API")
        teams = []

    def _get_rating(t: Dict[str, Any]):
        for k in ("rating", "dltv_rating", "rating_dltv", "elo", "rank", "score"):
            v = t.get(k)
            if v is not None:
                try:
                    return float(v)
                except Exception:
                    continue
        wins = t.get("wins") or 0
        losses = t.get("losses") or 0
        matches = (wins + losses) or t.get("matches_count") or t.get("games") or 0
        if matches:
            try:
                return (wins / matches) * matches
            except Exception:
                return float(matches)
        return 0.0

    def _get_matches_count(t: Dict[str, Any]):
        for k in ("matches_count", "games", "matches", "total_matches"):
            v = t.get(k)
            if v is not None:
                try:
                    return int(v)
                except Exception:
                    continue
        try:
            return int((t.get("wins") or 0) + (t.get("losses") or 0))
        except Exception:
            return 0

    filtered = []
    for t in teams:
        mc = _get_matches_count(t)
        if mc < min_matches:
            continue
        rating = _get_rating(t)
        t["_matches_count"] = mc
        t["_rating_value"] = rating
        filtered.append(t)

    filtered.sort(key=lambda x: x.get("_rating_value", 0.0), reverse=True)
    top = filtered[:top_n]

    _save_cache(TOP_TEAMS_CACHE, top)
    logger.info("Selected top %d teams (filtered from %d)", len(top), len(filtered))
    return top

def get_pro_teams_ids(top_n: int = 100, min_matches: int = 1) -> List[int]:
    teams = get_pro_teams(top_n=top_n, min_matches=min_matches)
    out = []
    for t in teams:
        try:
            tid = int(t.get("team_id") or t.get("id") or 0)
        except Exception:
            tid = 0
        if tid:
            out.append(tid)
    return out

def main_cli():
    parser = argparse.ArgumentParser(description="Dota Live Finder - командная утилита")
    parser.add_argument("--update-historical", action="store_true", help="Update historical matches")
    parser.add_argument("--team", type=int, help="Team id to fetch")
    parser.add_argument("--create-db", action="store_true", help="Create/verify database schema")
    parser.add_argument("--parallel-first", action="store_true", help="Use parallel-first mode for MultiAPIClient (testing only)")
    parser.add_argument("--top-n", type=int, default=100, help="Number of top teams to process")
    parser.add_argument("--min-matches", type=int, default=1, help="Minimum matches for team to be considered")
    parser.add_argument("--compute-analytics", action="store_true", help="Выполнить базовую статистику по базе")
    parser.add_argument("--analytics-detailed", action="store_true", help="Вывести топ-героев и топ-команды из базы")
    parser.add_argument("--teams-file", type=str, help="Path to file with team_id<TAB>name lines to update from")
    parser.add_argument("--teams-days", type=int, default=90, help="Days window when fetching team matches from teams-file")
    parser.add_argument("--teams-batch-size", type=int, default=300, help="Batch size for updating matches from teams-file")
    args = parser.parse_args()

    init_clients(parallel_first=bool(args.parallel_first))

    if args.create_db:
        create_db()
        logger.info("Database created/verified.")

    if args.compute_analytics:
        import sqlite3
        conn = sqlite3.connect("dota_hist.db")
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM matches")
        matches_count = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM player_matches")
        players_count = cur.fetchone()[0]
        conn.close()
        logger.info("Analytics: %d matches, %d player rows", matches_count, players_count)
        return

    if args.analytics_detailed:
        import sqlite3
        conn = sqlite3.connect("dota_hist.db")
        cur = conn.cursor()
        # Top 10 heroes by winrate
        cur.execute("""
            SELECT hero_id,
                   COUNT(*) AS games,
                   SUM(win) AS wins,
                   ROUND(100.0 * SUM(win) / COUNT(*), 2) AS winrate
            FROM player_matches
            GROUP BY hero_id
            HAVING games >= 10
            ORDER BY winrate DESC
            LIMIT 10;
        """)
        logger.info("Top 10 heroes by winrate:")
        for row in cur.fetchall():
            logger.info("Hero %s: %s%% winrate over %s games", row[0], row[3], row[1])

        # Top 10 teams by matches played
        cur.execute("""
            SELECT COALESCE(radiant_team_id, dire_team_id) AS team_id,
                   COUNT(*) AS matches_played
            FROM matches
            WHERE team_id IS NOT NULL
            GROUP BY team_id
            ORDER BY matches_played DESC
            LIMIT 10;
        """)
        logger.info("Top 10 teams by matches played:")
        for row in cur.fetchall():
            logger.info("Team %s: %s matches", row[0], row[1])
        conn.close()
        return

    if args.teams_file:
        # Read team ids from provided file and run update process
        teams_path = args.teams_file
        if not os.path.exists(teams_path):
            logger.error("Teams file not found: %s", teams_path)
            return

        # Parse file: accept lines like "12345<TAB>Name" or just "12345"
        team_ids = []
        with open(teams_path, "r", encoding="utf-8") as fh:
            for ln in fh:
                ln = ln.strip()
                if not ln:
                    continue
                parts = ln.split()
                # try to find first token that is integer-like
                tid = None
                for token in parts:
                    try:
                        tid = int(token)
                        break
                    except Exception:
                        continue
                if tid:
                    team_ids.append(tid)
        if not team_ids:
            logger.warning("No team ids parsed from %s", teams_path)
            return

        logger.info("Parsed %d team ids from %s", len(team_ids), teams_path)
        # Collect match ids for these teams
        init_clients(parallel_first=bool(args.parallel_first))
        all_match_ids = []
        for tid in team_ids:
            try:
                matches = fetch_matches_for_team(tid, days=int(args.teams_days), limit_per_call=100)
                logger.info("Team %s -> %d matches (raw)", tid, len(matches))
                for m in matches:
                    mid = m.get("match_id") or m.get("id") or m.get("matchId")
                    try:
                        if mid:
                            all_match_ids.append(int(mid))
                    except Exception:
                        continue
            except Exception as e:
                logger.exception("Failed to fetch matches for team %s: %s", tid, e)

        unique_ids = sorted(set(all_match_ids))
        if not unique_ids:
            logger.info("No match ids collected from teams file.")
            return

        logger.info("Updating historical DB for %d unique matches (from teams file)", len(unique_ids))
        # Process in batches
        batch_size = int(args.teams_batch_size or 300)
        for i in range(0, len(unique_ids), batch_size):
            batch = unique_ids[i:i+batch_size]
            logger.info("Processing batch %d..%d (%d ids)", i, i+len(batch)-1, len(batch))
            update_db_with_matches_parallel(batch, db=DB_PATH, max_workers=6, parallel_first=args.parallel_first)
        logger.info("Teams-file update finished.")
        return

    if args.update_historical:
        teams = get_pro_teams(top_n=args.top_n, min_matches=args.min_matches)
        if not teams:
            logger.warning("No teams fetched; aborting historical update.")
            return
        all_match_ids: List[int] = []
        for t in teams:
            try:
                team_id = int(t.get("team_id") or t.get("id") or 0)
            except Exception:
                team_id = 0
            if team_id:
                matches = fetch_matches_for_team(team_id, days=90, limit_per_call=100)
                for m in matches:
                    mid = m.get("match_id") or m.get("id") or m.get("matchId")
                    try:
                        if mid:
                            all_match_ids.append(int(mid))
                    except Exception:
                        continue
        if not all_match_ids:
            logger.info("No match ids collected from teams.")
            return
        unique_ids = sorted(set(all_match_ids))
        logger.info("Updating historical DB for %d unique matches", len(unique_ids))
        update_db_with_matches_parallel(unique_ids, max_workers=6, parallel_first=args.parallel_first)
        logger.info("Historical update finished.")
        return

    if args.team:
        team_id = int(args.team)
        logger.info("Fetching matches for team %s", team_id)
        matches = fetch_matches_for_team(team_id, days=365, limit_per_call=200)
        logger.info("Fetched %d matches for team %s", len(matches), team_id)
        update_db_with_matches_parallel([m.get("match_id") for m in matches if m.get("match_id")], max_workers=4)
        return

    teams = get_pro_teams(top_n=50, min_matches=1)
    if teams:
        logger.info("Pro teams count: %d", len(teams))
        for t in teams[:50]:
            name = t.get("name") or t.get("tag") or t.get("team_name") or "<unknown>"
            tid = t.get("team_id") or t.get("id") or 0
            print(f"{tid}\t{name}")
    else:
        logger.info("No teams available.")

if __name__ == "__main__":
    try:
        main_cli()
    except Exception as e:
        logger.exception("Unhandled exception in main: %s", e)
        sys.exit(1)

