#!/usr/bin/env python3
# create_indexes.py
# Создаёт индексы, запускает ANALYZE и выводит информацию о планах запросов.

import sqlite3
import shutil
import argparse
import sys
from pathlib import Path

DEFAULT_DB = "dota_hist.db"

INDEX_STATEMENTS = [
    "CREATE INDEX IF NOT EXISTS idx_pm_account ON player_matches(account_id)",
    "CREATE INDEX IF NOT EXISTS idx_matches_start_time ON matches(start_time)",
    "CREATE INDEX IF NOT EXISTS idx_pm_hero ON player_matches(hero_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_pm_match_account_slot ON player_matches(match_id, account_id, player_slot)"
]

EXPLAIN_QUERIES = [
    ("Find matches for an account", "SELECT match_id, start_time FROM player_matches WHERE account_id = ? LIMIT 5", (12345,)),
    ("Recent matches by time", "SELECT match_id, start_time FROM matches WHERE start_time >= strftime('%s','now','-7 days') ORDER BY start_time DESC LIMIT 5", ()),
    ("Find players by hero", "SELECT match_id, account_id, player_slot FROM player_matches WHERE hero_id = ? LIMIT 5", (1,))
]


def backup_db(db_path: Path, suffix: str = ".bak"):
    if not db_path.exists():
        raise FileNotFoundError(f"DB file not found: {db_path}")
    backup_path = db_path.with_suffix(db_path.suffix + suffix)
    idx = 0
    candidate = backup_path
    while candidate.exists():
        idx += 1
        candidate = backup_path.with_name(backup_path.stem + f".{idx}" + backup_path.suffix)
    shutil.copy2(db_path, candidate)
    print(f"Backup created: {candidate}")
    return candidate


def create_indexes_and_analyze(conn: sqlite3.Connection):
    cur = conn.cursor()
    for stmt in INDEX_STATEMENTS:
        print(f"Executing: {stmt}")
        cur.execute(stmt)
    conn.commit()
    print("Indexes created (if they did not exist). Running ANALYZE...")
    cur.execute("ANALYZE")
    conn.commit()
    print("ANALYZE finished.")


def list_indexes(conn: sqlite3.Connection, table: str):
    cur = conn.cursor()
    cur.execute("PRAGMA index_list(?)", (table,))
    rows = cur.fetchall()
    print(f"\nIndexes for table '{table}':")
    if not rows:
        print("  (no indexes)")
        return
    for r in rows:
        # r: (seq, name, unique, origin, partial)
        seq, name, unique, origin, partial = r
        print(f"  - {name}  unique={bool(unique)}  origin={origin}  partial={partial}")


def explain_query_plan(conn: sqlite3.Connection, sql: str, params=()):
    cur = conn.cursor()
    cur.execute("EXPLAIN QUERY PLAN " + sql, params)
    rows = cur.fetchall()
    return rows


def main():
    p = argparse.ArgumentParser(description="Create indexes, run ANALYZE and show index/plan info for dota_hist.db")
    p.add_argument("--db", type=str, default=DEFAULT_DB, help="Path to sqlite DB (default: dota_hist.db)")
    p.add_argument("--backup", action="store_true", help="Create a backup copy of the DB before changes")
    p.add_argument("--sample-account", type=int, default=12345, help="Sample account_id used in EXPLAIN examples")
    p.add_argument("--sample-hero", type=int, default=1, help="Sample hero_id used in EXPLAIN examples")
    args = p.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"Database not found: {db_path}", file=sys.stderr)
        sys.exit(2)

    if args.backup:
        try:
            backup_db(db_path)
        except Exception as e:
            print(f"Backup failed: {e}", file=sys.stderr)
            sys.exit(3)

    conn = sqlite3.connect(str(db_path))
    try:
        create_indexes_and_analyze(conn)

        # List indexes for relevant tables
        list_indexes(conn, "player_matches")
        list_indexes(conn, "matches")

        # Show EXPLAIN QUERY PLAN for sample queries
        print("\nEXPLAIN QUERY PLAN outputs:")
        for title, sql, _ in EXPLAIN_QUERIES:
            params = ()
            if "account_id" in sql:
                params = (args.sample_account,)
            elif "hero_id" in sql:
                params = (args.sample_hero,)
            print(f"\n-- {title}\nSQL: {sql}\nParams: {params}")
            rows = explain_query_plan(conn, sql, params)
            for r in rows:
                # typical row: (id, parent, notused, detail)
                print("  ", r)
    finally:
        conn.close()


if __name__ == "__main__":
    main()