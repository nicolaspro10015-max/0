#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fill_radiant_with_rawjson.py

Fill missing or invalid radiant_win values by querying OpenDota API and
store the full API JSON response into matches.raw_json.

Usage examples:
  # Dry run: show what would be updated (no DB changes)
  python fill_radiant_with_rawjson.py --db dota_hist.db --dry-run --limit 50

  # Real run, overwrite raw_json with API response
  python fill_radiant_with_rawjson.py --db dota_hist.db --batch 50 --delay 0.3 --yes

  # Real run, but preserve existing raw_json if present
  python fill_radiant_with_rawjson.py --db dota_hist.db --preserve-raw --yes
"""
from __future__ import annotations

import argparse
import json
import logging
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from typing import List, Optional, Tuple

import requests

API_URL_TEMPLATE = "https://api.opendota.com/api/matches/{match_id}"
DEFAULT_DB = "dota_hist.db"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("fill_radiant_rawjson")


def parse_args():
    p = argparse.ArgumentParser(description="Fill radiant_win and save full API JSON into raw_json")
    p.add_argument("--db", type=str, default=DEFAULT_DB, help="Path to SQLite DB")
    p.add_argument("--batch", type=int, default=100, help="DB update batch size")
    p.add_argument("--delay", type=float, default=0.25, help="Delay between API requests (seconds)")
    p.add_argument("--limit", type=int, default=0, help="Limit number of matches to process (0 = all)")
    p.add_argument("--start", type=int, default=0, help="Only process matches with match_id >= START")
    p.add_argument("--dry-run", action="store_true", help="Do not modify DB, only show what would be changed")
    p.add_argument("--yes", action="store_true", help="Auto-confirm backup and updates")
    p.add_argument("--timeout", type=float, default=10.0, help="HTTP request timeout (seconds)")
    p.add_argument("--retries", type=int, default=3, help="Retries for API calls on failure")
    p.add_argument("--preserve-raw", action="store_true", help="Do not overwrite existing raw_json (keep if present)")
    return p.parse_args()


def backup_db(db_path: str) -> str:
    src = Path(db_path)
    if not src.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")
    dst = src.with_suffix(src.suffix + ".bak")
    i = 0
    final_dst = dst
    while final_dst.exists():
        i += 1
        final_dst = dst.with_name(dst.stem + f".bak{i}" + dst.suffix)
    shutil.copy2(src, final_dst)
    logger.info("Backup created: %s", final_dst)
    return str(final_dst)


def ensure_raw_json_column(conn: sqlite3.Connection):
    cur = conn.cursor()
    cur.execute("PRAGMA table_info(matches)")
    cols = [r[1] for r in cur.fetchall()]
    if "raw_json" not in cols:
        logger.info("Column raw_json not found in matches - adding column")
        cur.execute("ALTER TABLE matches ADD COLUMN raw_json TEXT")
        conn.commit()
        logger.info("Column raw_json added")
    else:
        logger.debug("Column raw_json already exists")


def fetch_candidates(conn: sqlite3.Connection, start_id: int = 0, limit: Optional[int] = None) -> List[Tuple[int, Optional[int]]]:
    """
    Select match_id and current radiant_win for rows that need filling.
    Criteria: radiant_win IS NULL OR radiant_win NOT IN (0,1)
    """
    cur = conn.cursor()
    q = "SELECT match_id, radiant_win FROM matches WHERE (radiant_win IS NULL OR radiant_win NOT IN (0,1))"
    params = []
    if start_id:
        q += " AND match_id >= ?"
        params.append(int(start_id))
    q += " ORDER BY match_id"
    if limit and limit > 0:
        q += " LIMIT ?"
        params.append(int(limit))
    cur.execute(q, params)
    rows = cur.fetchall()
    return [(int(r[0]), r[1]) for r in rows]


def get_match_from_api(match_id: int, timeout: float = 10.0, retries: int = 3) -> Optional[dict]:
    url = API_URL_TEMPLATE.format(match_id=match_id)
    attempt = 0
    backoff = 1.0
    while attempt <= retries:
        try:
            r = requests.get(url, timeout=timeout)
            if r.status_code == 200:
                try:
                    return r.json()
                except Exception:
                    logger.error("Invalid JSON for match %s", match_id)
                    return None
            if r.status_code == 404:
                logger.debug("Match %s not found (404)", match_id)
                return None
            if r.status_code == 429:
                wait = backoff
                logger.warning("Rate limited on match %s. Sleeping %.1fs", match_id, wait)
                time.sleep(wait)
                backoff *= 2
                attempt += 1
                continue
            logger.warning("HTTP %s for match %s", r.status_code, match_id)
        except requests.RequestException as e:
            logger.debug("Request error for match %s: %s", match_id, e)
        attempt += 1
        time.sleep(backoff)
        backoff *= 2
    logger.error("Failed to fetch match %s after %d attempts", match_id, retries)
    return None


def extract_radiant_from_payload(payload: dict) -> Optional[int]:
    if payload is None:
        return None
    rv = payload.get("radiant_win")
    if isinstance(rv, bool):
        return 1 if rv else 0
    if isinstance(rv, (int, float)):
        try:
            return 1 if int(rv) != 0 else 0
        except Exception:
            return None
    if isinstance(rv, str):
        s = rv.strip().lower()
        if s in ("true", "1", "yes", "radiant"):
            return 1
        if s in ("false", "0", "no", "dire"):
            return 0
    nested = payload.get("result") or {}
    if isinstance(nested, dict) and "radiant_win" in nested:
        return extract_radiant_from_payload(nested)
    return None


def update_batch(conn: sqlite3.Connection, updates: List[Tuple[int, int, str]], preserve_raw: bool):
    """
    updates: list of (match_id, radiant_win, raw_json_str)
    If preserve_raw is True, do not overwrite raw_json when it is already non-null.
    """
    if not updates:
        return 0
    cur = conn.cursor()
    if preserve_raw:
        # update radiant_win and set raw_json only if raw_json IS NULL or empty
        cur.executemany(
            "UPDATE matches SET radiant_win = ?, raw_json = CASE WHEN raw_json IS NULL OR raw_json = '' THEN ? ELSE raw_json END WHERE match_id = ?",
            [(rv, raw, mid) for (mid, rv, raw) in updates]
        )
    else:
        cur.executemany(
            "UPDATE matches SET radiant_win = ?, raw_json = ? WHERE match_id = ?",
            [(rv, raw, mid) for (mid, rv, raw) in updates]
        )
    conn.commit()
    return len(updates)


def main():
    args = parse_args()
    db_path = args.db
    batch_size = max(1, args.batch)
    delay = max(0.0, float(args.delay))
    limit = args.limit if args.limit and args.limit > 0 else None
    start_id = args.start
    dry_run = args.dry_run
    auto_yes = args.yes
    preserve_raw = args.preserve_raw

    db_file = Path(db_path)
    if not db_file.exists():
        logger.error("Database not found: %s", db_path)
        sys.exit(1)

    logger.info("Database: %s", db_path)
    logger.info("Batch size: %d, delay: %.3fs, dry_run: %s, preserve_raw: %s", batch_size, delay, dry_run, preserve_raw)

    conn = sqlite3.connect(db_path)
    try:
        ensure_raw_json_column(conn)

        candidates = fetch_candidates(conn, start_id=start_id, limit=limit)
        total = len(candidates)
        logger.info("Found %d candidate matches to process", total)
        if total == 0:
            logger.info("Nothing to do. Exiting.")
            return

        sample = candidates[:10]
        logger.info("Sample candidates (first 10): %s", sample)

        if not dry_run:
            if not auto_yes:
                resp = input("Create backup of DB before updating? [y/N]: ").strip().lower()
                if resp not in ("y", "yes"):
                    logger.info("User declined backup. Exiting.")
                    return
            backup_db(db_path)

        updates: List[Tuple[int, int, str]] = []
        processed = 0
        updated_total = 0
        failed = 0

        for match_id, current in candidates:
            processed += 1
            if start_id and match_id < start_id:
                continue

            payload = get_match_from_api(match_id, timeout=args.timeout, retries=args.retries)
            if payload is None:
                logger.debug("No payload for match %s", match_id)
                failed += 1
                time.sleep(delay)
                continue

            rv = extract_radiant_from_payload(payload)
            raw_json_str = json.dumps(payload, ensure_ascii=False)

            if rv is None:
                logger.debug("Could not extract radiant_win for match %s", match_id)
                failed += 1
                time.sleep(delay)
                continue

            if current is not None and (current == rv):
                logger.debug("Match %s already has correct radiant_win=%s", match_id, rv)
            else:
                updates.append((match_id, rv, raw_json_str))

            if len(updates) >= batch_size:
                logger.info("Committing batch of %d updates (processed %d/%d)", len(updates), processed, total)
                if not dry_run:
                    n = update_batch(conn, updates, preserve_raw=preserve_raw)
                    updated_total += n
                else:
                    updated_total += len(updates)
                updates = []

            time.sleep(delay)

        if updates:
            logger.info("Committing final batch of %d updates", len(updates))
            if not dry_run:
                n = update_batch(conn, updates, preserve_raw=preserve_raw)
                updated_total += n
            else:
                updated_total += len(updates)

        logger.info("Done. Processed: %d, Updated: %d, Failed fetch/extract: %d", processed, updated_total, failed)

        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM matches")
        total_rows = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM matches WHERE radiant_win = 1")
        wins = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM matches WHERE radiant_win = 0")
        losses = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM matches WHERE radiant_win IS NULL")
        nulls = cur.fetchone()[0]

        logger.info("Final stats total=%d wins=%d losses=%d nulls=%d", total_rows, wins, losses, nulls)

    finally:
        conn.close()


if __name__ == "__main__":
    main()
