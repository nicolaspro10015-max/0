#!/usr/bin/env python3
# rebuild_indexes_for_bulk_load.py
# Удаляет индексы перед массовой загрузкой, выполняет загрузку, затем восстанавливает индексы и запускает ANALYZE.

import sqlite3
import shutil
from pathlib import Path
import argparse
import sys
import time

DB_DEFAULT = "dota_hist.db"

# Индексы, которые мы хотим временно удалить и затем восстановить
INDEXES = [
    ("idx_pm_account", "player_matches"),
    ("idx_matches_start_time", "matches"),
    ("idx_pm_hero", "player_matches"),
    ("idx_pm_match_account_slot", "player_matches")  # уникальный индекс
]

# SQL для воссоздания индексов (используйте те же определения, что и хотите иметь)
RECREATE_SQL = [
    "CREATE INDEX IF NOT EXISTS idx_pm_account ON player_matches(account_id)",
    "CREATE INDEX IF NOT EXISTS idx_matches_start_time ON matches(start_time)",
    "CREATE INDEX IF NOT EXISTS idx_pm_hero ON player_matches(hero_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_pm_match_account_slot ON player_matches(match_id, account_id, player_slot)"
]


def backup_db(db_path: Path, suffix: str = ".bak"):
    if not db_path.exists():
        raise FileNotFoundError(f"DB file not found: {db_path}")
    ts = time.strftime("%Y%m%d%H%M%S")
    backup_path = db_path.with_name(db_path.stem + f".backup.{ts}" + db_path.suffix)
    shutil.copy2(db_path, backup_path)
    print(f"Backup created: {backup_path}")
    return backup_path


def drop_indexes(conn: sqlite3.Connection):
    cur = conn.cursor()
    for idx_name, table in INDEXES:
        try:
            cur.execute(f"DROP INDEX IF EXISTS {idx_name}")
            print(f"Dropped index if existed: {idx_name}")
        except Exception as e:
            print(f"Warning dropping index {idx_name}: {e}")
    conn.commit()


def recreate_indexes(conn: sqlite3.Connection):
    cur = conn.cursor()
    for sql in RECREATE_SQL:
        try:
            cur.execute(sql)
            print(f"Executed: {sql}")
        except Exception as e:
            print(f"Error creating index with SQL [{sql}]: {e}")
    conn.commit()


def analyze(conn: sqlite3.Connection):
    cur = conn.cursor()
    cur.execute("ANALYZE")
    conn.commit()
    print("ANALYZE finished.")


def bulk_load_fn(conn: sqlite3.Connection, args):
    """
    Место для вашей логики массовой загрузки.
    Пример: читать CSV/JSON и вставлять в player_matches или matches.
    Важно: использовать транзакции и executemany для скорости.
    Замените содержимое этой функции под ваши данные.
    """
    cur = conn.cursor()
    # Пример-заглушка: ничего не делает
    print("bulk_load_fn: здесь должна быть ваша логика импорта. Ничего не сделано.")
    # Пример массовой вставки (раскомментируйте и адаптируйте):
    # rows = [(1, 2, 3), (4, 5, 6)]
    # cur.executemany("INSERT OR REPLACE INTO player_matches (match_id, account_id, hero_id) VALUES (?, ?, ?)", rows)
    conn.commit()


def main():
    p = argparse.ArgumentParser(description="Rebuild indexes around bulk load to speed up inserts")
    p.add_argument("--db", type=str, default=DB_DEFAULT, help="Path to sqlite DB")
    p.add_argument("--backup", action="store_true", help="Create backup before changes")
    p.add_argument("--dry-run", action="store_true", help="Do not perform bulk load; only drop/recreate indexes")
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
        # 1. Drop indexes
        print("Dropping indexes...")
        drop_indexes(conn)

        # 2. Optional dry run: skip bulk load
        if args.dry_run:
            print("Dry run mode: skipping bulk load.")
        else:
            # 3. Bulk load (user-provided logic)
            print("Starting bulk load...")
            start = time.time()
            bulk_load_fn(conn, args)
            elapsed = time.time() - start
            print(f"Bulk load finished in {elapsed:.2f}s")

        # 4. Recreate indexes
        print("Recreating indexes...")
        recreate_indexes(conn)

        # 5. Analyze
        print("Running ANALYZE...")
        analyze(conn)

        # 6. Summary
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM matches")
        matches_count = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM player_matches")
        pm_count = cur.fetchone()[0]
        print(f"Summary: matches={matches_count}, player_matches={pm_count}")

    finally:
        conn.close()


if __name__ == "__main__":
    main()