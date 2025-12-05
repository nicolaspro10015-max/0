#!/usr/bin/env python3
# migrate_add_duration.py
# -*- coding: utf-8 -*-
"""
Миграция: добавить колонку `duration` в таблицу `matches` (если отсутствует),
опционально создать резервную копию БД и заполнить значения duration из raw_json.

Примеры использования:
  python migrate_add_duration.py --db dota_hist.db --backup
  python migrate_add_duration.py --db dota_hist.db --fill
  python migrate_add_duration.py --db dota_hist.db --backup --fill

Скрипт безопасен для повторного запуска (idempotent).
"""
from pathlib import Path
import sqlite3
import logging
import argparse
import sys
import shutil
import json
from typing import Optional

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("migrate_add_duration")


def backup_db(db_path: Path, suffix: str = ".bak") -> Path:
    """
    Создаёт резервную копию файла БД рядом с оригиналом.
    Возвращает путь к бэкап-файлу.
    """
    if not db_path.exists():
        raise FileNotFoundError(f"DB file not found: {db_path}")
    backup_path = db_path.with_suffix(db_path.suffix + suffix)
    idx = 0
    candidate = backup_path
    while candidate.exists():
        idx += 1
        candidate = backup_path.with_name(backup_path.stem + f".{idx}" + backup_path.suffix)
    shutil.copy2(db_path, candidate)
    logger.info("Backup created: %s", candidate)
    return candidate


def has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    cur = conn.cursor()
    cur.execute(f"PRAGMA table_info({table})")
    cols = [r[1] for r in cur.fetchall()]
    return column in cols


def add_duration_column(conn: sqlite3.Connection, table: str = "matches", column: str = "duration") -> bool:
    """
    Добавляет колонку duration INTEGER, если её нет.
    Возвращает True, если колонка была добавлена, False если уже существовала.
    """
    if has_column(conn, table, column):
        logger.info("Column '%s' already exists in %s", column, table)
        return False
    logger.info("Adding column '%s' to table %s", column, table)
    cur = conn.cursor()
    cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER")
    conn.commit()
    logger.info("Column '%s' added", column)
    return True


def fill_duration_from_raw(conn: sqlite3.Connection, table: str = "matches", raw_col: str = "raw_json", duration_col: str = "duration", limit: Optional[int] = None) -> int:
    """
    Пробегает по записям, у которых duration NULL или 0, пытается извлечь длительность из raw_json
    (поля duration, game_duration, match_duration) и обновляет колонку duration.
    Возвращает число обновлённых записей.
    """
    cur = conn.cursor()
    cur.execute(f"PRAGMA table_info({table})")
    cols = [r[1] for r in cur.fetchall()]
    if raw_col not in cols:
        logger.error("Column '%s' not found in table %s; cannot fill duration from raw", raw_col, table)
        return 0
    if duration_col not in cols:
        logger.error("Column '%s' not found in table %s; cannot update", duration_col, table)
        return 0

    q = f"SELECT match_id, {raw_col} FROM {table} WHERE {duration_col} IS NULL OR {duration_col} = 0"
    if limit:
        q += f" LIMIT {int(limit)}"
    cur.execute(q)
    rows = cur.fetchall()
    if not rows:
        logger.info("No rows found to update duration")
        return 0

    updated = 0
    for match_id, raw in rows:
        try:
            if not raw:
                continue
            if isinstance(raw, (bytes, bytearray)):
                raw = raw.decode("utf-8", errors="ignore")
            if isinstance(raw, str):
                data = json.loads(raw)
            elif isinstance(raw, dict):
                data = raw
            else:
                continue
            dur = None
            for key in ("duration", "game_duration", "match_duration", "length", "match_time"):
                if key in data and data[key] is not None:
                    try:
                        dur = int(data[key])
                        break
                    except Exception:
                        try:
                            dur = int(float(data[key]))
                            break
                        except Exception:
                            continue
            if dur is not None:
                cur.execute(f"UPDATE {table} SET {duration_col} = ? WHERE match_id = ?", (dur, match_id))
                updated += 1
        except Exception:
            continue

    conn.commit()
    logger.info("Updated duration for %d rows", updated)
    return updated


def ensure_table_exists(conn: sqlite3.Connection, table: str = "matches"):
    """
    If table missing, create a minimal schema to avoid migration failure in new environments.
    """
    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))
    if cur.fetchone() is None:
        logger.warning("Table '%s' not found; creating minimal schema", table)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS matches (
            match_id INTEGER PRIMARY KEY,
            start_time INTEGER,
            radiant_team_id INTEGER,
            dire_team_id INTEGER,
            raw_json TEXT
        );
        """)
        conn.commit()
        logger.info("Minimal table '%s' created", table)


def parse_args():
    p = argparse.ArgumentParser(description="Migrate DB: add duration column and optionally fill it from raw_json")
    p.add_argument("--db", type=str, default="dota_hist.db", help="Path to sqlite DB (default: dota_hist.db)")
    p.add_argument("--backup", action="store_true", help="Create a backup copy of the DB before migration")
    p.add_argument("--fill", action="store_true", help="After adding column, fill duration from raw_json")
    p.add_argument("--fill-limit", type=int, default=0, help="Limit number of rows to process when filling (0 = no limit)")
    p.add_argument("--no-create-table", action="store_true", help="Do not create minimal table if it is missing")
    p.add_argument("--verbose", action="store_true", help="Enable debug logging")
    return p.parse_args()


def main():
    args = parse_args()
    if args.verbose:
        logger.setLevel(logging.DEBUG)

    db_path = Path(args.db)
    if not db_path.exists():
        logger.error("Database file not found: %s", db_path)
        sys.exit(1)

    if args.backup:
        try:
            backup_db(db_path)
        except Exception as e:
            logger.exception("Backup failed: %s", e)
            sys.exit(2)

    conn = sqlite3.connect(str(db_path))
    try:
        if not args.no_create_table:
            ensure_table_exists(conn, table="matches")

        try:
            add_duration_column(conn, table="matches", column="duration")
        except sqlite3.OperationalError as e:
            logger.exception("Failed to add column 'duration': %s", e)
            conn.close()
            sys.exit(3)

        if args.fill:
            limit = args.fill_limit if args.fill_limit and args.fill_limit > 0 else None
            try:
                fill_duration_from_raw(conn, table="matches", raw_col="raw_json", duration_col="duration", limit=limit)
            except Exception as e:
                logger.exception("Filling duration failed: %s", e)
                conn.close()
                sys.exit(4)

    finally:
        try:
            conn.close()
        except Exception:
            pass

    logger.info("Migration finished successfully")
    sys.exit(0)


if __name__ == "__main__":
    main()
