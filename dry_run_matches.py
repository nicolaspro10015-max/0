# dry_run_save_ids_and_compare.py
# -*- coding: utf-8 -*-
import os
import json
import logging
import sqlite3
from typing import List
from historical_db import init_clients, fetch_matches_for_team

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
logger = logging.getLogger("dry_run_save_compare")

TEAMS_FILE = "teams.txt"
DAYS = 30
LIMIT_PER_CALL = 100
OUT_IDS = "dry_run_ids.json"
OUT_SUMMARY = "dry_run_summary.json"
DB_PATH = "dota_hist.db"  # adjust if your DB path differs

def parse_team_ids(path: str) -> List[int]:
    ids = []
    if not os.path.exists(path):
        logger.error("Teams file not found: %s", path)
        return ids
    with open(path, "r", encoding="utf-8") as fh:
        for ln in fh:
            ln = ln.strip()
            if not ln:
                continue
            parts = ln.split()
            tid = None
            for token in parts:
                try:
                    tid = int(token)
                    break
                except Exception:
                    continue
            if tid:
                ids.append(tid)
    return ids

def collect_match_ids(team_ids: List[int], days: int = DAYS, limit: int = LIMIT_PER_CALL) -> List[int]:
    init_clients()  # ensure clients ready
    all_ids = []
    for tid in team_ids:
        try:
            matches = fetch_matches_for_team(tid, days=days, limit_per_call=limit)
            logger.info("Team %s -> %d matches (raw)", tid, len(matches))
            for m in matches:
                mid = m.get("match_id") or m.get("id") or m.get("matchId")
                if mid:
                    try:
                        all_ids.append(int(mid))
                    except Exception:
                        continue
        except Exception as e:
            logger.exception("Failed to fetch matches for team %s: %s", tid, e)
    unique = sorted(set(all_ids))
    return unique

def compare_with_db(match_ids: List[int], db_path: str = DB_PATH) -> dict:
    if not os.path.exists(db_path):
        logger.warning("Database file not found: %s", db_path)
        return {"existing_in_db": 0, "total_found": len(match_ids), "new_matches": len(match_ids)}
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    # To avoid huge IN clause, check in chunks
    existing = 0
    CHUNK = 1000
    for i in range(0, len(match_ids), CHUNK):
        chunk = match_ids[i:i+CHUNK]
        placeholders = ",".join("?" for _ in chunk)
        try:
            cur.execute(f"SELECT COUNT(*) FROM matches WHERE match_id IN ({placeholders})", chunk)
            cnt = cur.fetchone()[0] or 0
            existing += cnt
        except Exception as e:
            logger.exception("DB query failed for chunk %d..%d: %s", i, i+len(chunk)-1, e)
    conn.close()
    total = len(match_ids)
    return {"existing_in_db": existing, "total_found": total, "new_matches": total - existing}

def main():
    team_ids = parse_team_ids(TEAMS_FILE)
    if not team_ids:
        logger.error("No team ids parsed; aborting.")
        return
    logger.info("Parsed %d team ids from %s", len(team_ids), TEAMS_FILE)

    ids = collect_match_ids(team_ids, days=DAYS, limit=LIMIT_PER_CALL)
    logger.info("Collected %d unique match ids", len(ids))

    # Save ids
    with open(OUT_IDS, "w", encoding="utf-8") as f:
        json.dump(ids, f)
    logger.info("Saved %d ids to %s", len(ids), OUT_IDS)

    # Compare with DB
    cmp_res = compare_with_db(ids, db_path=DB_PATH)
    logger.info("Existing in DB: %d; New: %d; Total found: %d", cmp_res["existing_in_db"], cmp_res["new_matches"], cmp_res["total_found"])

    # Write summary
    summary = {
        "teams_count": len(team_ids),
        "unique_match_ids": cmp_res["total_found"],
        "existing_in_db": cmp_res["existing_in_db"],
        "new_matches": cmp_res["new_matches"],
        "ids_file": OUT_IDS
    }
    with open(OUT_SUMMARY, "w", encoding="utf-8") as f:
        json.dump(summary, f)
    logger.info("Summary written to %s", OUT_SUMMARY)

if __name__ == "__main__":
    main()
