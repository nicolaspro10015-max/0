#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
create_match_hero_counts.py

Create table match_hero_counts(match_id, hero_id, count) in dota_hist.db.

Usage:
  python create_match_hero_counts.py --db dota_hist.db [--backup] [--dry-run]

Options:
  --db PATH     Path to SQLite DB (default: dota_hist.db)
  --backup      Create a backup copy before making changes
  --dry-run     Do not write to DB, only report counts
"""

import sqlite3
import json
import argparse
import shutil
import time
from pathlib import Path
from collections import defaultdict

def backup_db(db_path: Path) -> Path:
    ts = time.strftime("%Y%m%d%H%M%S")
    dst = db_path.with_name(db_path.stem + f".backup.{ts}" + db_path.suffix)
    shutil.copy2(db_path, dst)
    print("Backup created:", dst)
    return dst

def ensure_table(conn: sqlite3.Connection):
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS match_hero_counts (
      match_id INTEGER,
      hero_id INTEGER,
      count INTEGER,
      PRIMARY KEY (match_id, hero_id)
    );
    """)
    conn.commit()

def load_from_match_features(conn: sqlite3.Connection):
    """
    Read hero_counts JSON from match_features and return:
      dict[match_id] -> dict[hero_id] = count
    """
    cur = conn.cursor()
    cur.execute("SELECT match_id, hero_counts FROM match_features WHERE hero_counts IS NOT NULL AND hero_counts != ''")
    rows = cur.fetchall()
    result = defaultdict(lambda: defaultdict(int))
    for match_id, hc_text in rows:
        try:
            if isinstance(hc_text, (bytes, bytearray)):
                hc_text = hc_text.decode("utf-8", errors="ignore")
            hc = json.loads(hc_text)
            # Expecting hc as {hero_id: count}
            for hid, cnt in hc.items():
                try:
                    hid_i = int(hid)
                    cnt_i = int(cnt)
                    result[int(match_id)][hid_i] += cnt_i
                except Exception:
                    continue
        except Exception:
            continue
    return result

def load_from_player_matches(conn: sqlite3.Connection, exclude_match_ids):
    """
    Aggregate hero counts from player_matches for matches not in exclude_match_ids.
    Returns dict[match_id] -> dict[hero_id] = count
    """
    cur = conn.cursor()
    q = "SELECT match_id, hero_id, COUNT(*) as cnt FROM player_matches"
    params = ()
    if exclude_match_ids:
        placeholders = ",".join("?" for _ in exclude_match_ids)
        q += f" WHERE match_id NOT IN ({placeholders})"
        params = tuple(exclude_match_ids)
    q += " GROUP BY match_id, hero_id"
    cur.execute(q, params)
    rows = cur.fetchall()
    result = defaultdict(lambda: defaultdict(int))
    for match_id, hero_id, cnt in rows:
        try:
            result[int(match_id)][int(hero_id)] += int(cnt)
        except Exception:
            continue
    return result

def upsert_match_hero_counts(conn: sqlite3.Connection, data, dry_run=False):
    """
    Insert or replace rows into match_hero_counts.
    data: dict match_id -> {hero_id: count}
    Returns number of rows written (or would be written in dry-run).
    """
    total_rows = 0
    if dry_run:
        for m, heroes in data.items():
            total_rows += len(heroes)
        print("Dry run: would insert rows:", total_rows)
        return total_rows

    cur = conn.cursor()
    cur.execute("BEGIN")
    for match_id, heroes in data.items():
        for hero_id, cnt in heroes.items():
            cur.execute("""
            INSERT OR REPLACE INTO match_hero_counts (match_id, hero_id, count)
            VALUES (?, ?, ?)
            """, (match_id, hero_id, cnt))
            total_rows += 1
    conn.commit()
    return total_rows

def summary_checks(conn: sqlite3.Connection):
    cur = conn.cursor()
    cur.execute("SELECT COUNT(DISTINCT match_id) FROM match_hero_counts")
    matches = cur.fetchone()[0]
    cur.execute("SELECT SUM(count) FROM match_hero_counts")
    total_counts = cur.fetchone()[0] or 0
    print("Summary: distinct matches in match_hero_counts =", matches)
    print("Summary: sum of hero counts =", total_counts)
    return matches, total_counts

def main():
    parser = argparse.ArgumentParser(description="Create match_hero_counts from match_features or player_matches")
    parser.add_argument("--db", type=str, default="dota_hist.db", help="Path to sqlite DB (default: dota_hist.db)")
    parser.add_argument("--backup", action="store_true", help="Create a backup copy before changes")
    parser.add_argument("--dry-run", action="store_true", help="Do not write to DB, only report counts")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print("Database not found:", db_path)
        return

    if args.backup:
        backup_db(db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        ensure_table(conn)

        # 1) Load hero_counts from match_features
        mf_data = load_from_match_features(conn)
        print("Loaded hero_counts from match_features for matches:", len(mf_data))

        # 2) Aggregate from player_matches for matches not covered
        covered = list(mf_data.keys())
        pm_data = load_from_player_matches(conn, covered)
        print("Aggregated hero counts from player_matches for matches:", len(pm_data))

        # Merge pm_data into mf_data
        for m, heroes in pm_data.items():
            if m not in mf_data:
                mf_data[m] = heroes
            else:
                for hid, cnt in heroes.items():
                    mf_data[m][hid] += cnt

        total_pairs = sum(len(h) for h in mf_data.values())
        print("Total match-hero pairs to write:", total_pairs)

        written = upsert_match_hero_counts(conn, mf_data, dry_run=args.dry_run)
        if args.dry_run:
            print("Dry run complete.")
        else:
            print("Inserted/updated rows:", written)
            summary_checks(conn)

    finally:
        conn.close()

if __name__ == "__main__":
    main()