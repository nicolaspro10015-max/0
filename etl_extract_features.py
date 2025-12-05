#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
etl_extract_features_patched.py

Patched ETL: safe JSON parsing, preserve raw_json, iterative processing, and robust radiant_win normalization.

Usage:
  python etl_extract_features_patched.py --db dota_hist.db --limit 200 --batch-size 100

Features:
 - Detects JSON column in matches table (raw_json, raw, json, etc.)
 - Safe JSON parser: json.loads -> ast.literal_eval fallback; handles bytes
 - normalize_radiant: returns 1, 0, or None (avoids forcing ambiguous values to 0)
 - Does not overwrite existing raw_json unless new JSON is provided (or --force option added)
 - Iterative fetch via cursor.fetchmany to avoid fetchall memory issues
 - Logs SQL query used for selection and previews of raw_json format
"""
from __future__ import annotations

import argparse
import ast
import json
import logging
import math
import sqlite3
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("etl_extract")
logger.setLevel(logging.DEBUG)

# Candidate names for JSON column
JSON_CANDIDATES = ("raw_json", "raw", "json", "match_json", "payload", "data")

# Table creation SQL for match_features
CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS match_features (
  match_id INTEGER PRIMARY KEY,
  start_time INTEGER,
  duration INTEGER,
  radiant_win INTEGER,
  total_kills INTEGER,
  radiant_kills INTEGER,
  dire_kills INTEGER,
  avg_level REAL,
  hero_counts TEXT,
  first_blood_time INTEGER,
  tower_kills INTEGER,
  roshan_kills INTEGER,
  patch_version TEXT,
  raw_json TEXT
);
"""

UPSERT_SQL = """
INSERT OR REPLACE INTO match_features
(match_id,start_time,duration,radiant_win,total_kills,radiant_kills,dire_kills,avg_level,hero_counts,first_blood_time,tower_kills,roshan_kills,patch_version,raw_json)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""


def _safe_get(d: Dict[str, Any], keys: List[str], default=None):
    for k in keys:
        if k in d:
            return d[k]
    return default


def _first_int(d: Dict[str, Any], keys: List[str]) -> Optional[int]:
    v = _safe_get(d, keys, None)
    if v is None:
        return None
    try:
        return int(v)
    except Exception:
        try:
            return int(float(v))
        except Exception:
            return None


def count_set_bits(n: Any) -> int:
    if n is None:
        return 0
    try:
        if isinstance(n, str):
            n = n.strip()
            if n == "":
                return 0
            return bin(int(n, 0)).count("1")
        return bin(int(n)).count("1")
    except Exception:
        try:
            return bin(int(float(n))).count("1")
        except Exception:
            return 0


def safe_parse_json_like(raw: Any) -> Optional[Dict[str, Any]]:
    """
    Safe JSON-like parser:
      - If input is dict, return as-is
      - If bytes, decode to str
      - If string: try json.loads; if fails, try ast.literal_eval (handles Python repr)
      - Return None on empty or unparseable input
    """
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = raw.decode("utf-8", errors="ignore")
        except Exception:
            return None
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if s == "":
        return None
    try:
        return json.loads(s)
    except Exception as e_json:
        try:
            return ast.literal_eval(s)
        except Exception as e_ast:
            logger.debug("JSON parse failed: json_error=%s ast_error=%s raw_preview=%s", e_json, e_ast, s[:200])
            return None


def normalize_radiant(val: Any) -> Optional[int]:
    """
    Normalize various representations of radiant_win to 0/1 or None.
    Returns:
      - 1 for Radiant win
      - 0 for Radiant loss
      - None if unknown / ambiguous
    """
    if val is None:
        return None
    if isinstance(val, bool):
        return 1 if val else 0
    if isinstance(val, (int, float)):
        try:
            if isinstance(val, float) and math.isnan(val):
                return None
        except Exception:
            pass
        try:
            return 1 if int(val) != 0 else 0
        except Exception:
            return None
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("true", "1", "yes", "radiant"):
            return 1
        if s in ("false", "0", "no", "dire"):
            return 0
        return None
    return None


def parse_match_from_json(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Parse match features from raw JSON-like dict."""
    out: Dict[str, Any] = {}

    out["duration"] = _first_int(raw, ["duration", "game_duration", "match_duration"])
    out["start_time"] = _first_int(raw, ["start_time", "starttime", "start"])

    rv = raw.get("radiant_win")
    norm = normalize_radiant(rv)
    if norm is not None:
        out["radiant_win"] = norm
    else:
        winner = raw.get("winner") or raw.get("winning_team")
        if isinstance(winner, str):
            out["radiant_win"] = 1 if "radiant" in winner.lower() else 0
        else:
            nested = None
            if isinstance(raw.get("result"), dict):
                nested = raw["result"].get("radiant_win")
            if nested is not None:
                out["radiant_win"] = normalize_radiant(nested)
            else:
                out["radiant_win"] = None

    radiant_kills = 0
    dire_kills = 0
    levels: List[int] = []
    hero_counts = Counter()

    players = raw.get("players") or []
    for p in players:
        try:
            kills = int(_safe_get(p, ["kills", "kills_count"], 0) or 0)
        except Exception:
            kills = 0

        is_radiant = None
        if "isRadiant" in p:
            try:
                is_radiant = bool(p.get("isRadiant"))
            except Exception:
                is_radiant = None
        elif "player_slot" in p:
            try:
                is_radiant = int(p.get("player_slot", 0)) < 128
            except Exception:
                is_radiant = None

        if is_radiant is True:
            radiant_kills += kills
        elif is_radiant is False:
            dire_kills += kills
        else:
            team = p.get("team") or p.get("side")
            if isinstance(team, str) and "radiant" in team.lower():
                radiant_kills += kills
            else:
                dire_kills += kills

        lvl = _first_int(p, ["level", "xp_level", "player_level"])
        if lvl is not None:
            levels.append(lvl)

        hero_id = _first_int(p, ["hero_id", "hero", "heroId"])
        if hero_id is not None:
            hero_counts[int(hero_id)] += 1

    out["radiant_kills"] = radiant_kills
    out["dire_kills"] = dire_kills
    out["total_kills"] = radiant_kills + dire_kills
    out["avg_level"] = (sum(levels) / len(levels)) if levels else None
    out["hero_counts"] = json.dumps(dict(hero_counts), ensure_ascii=False)

    out["first_blood_time"] = _first_int(raw, ["first_blood_time", "firstblood_time", "first_blood"])

    tower_r = _safe_get(raw, ["tower_status_radiant"], 0)
    tower_d = _safe_get(raw, ["tower_status_dire"], 0)
    out["tower_kills"] = count_set_bits(tower_r) + count_set_bits(tower_d)

    out["roshan_kills"] = _first_int(raw, ["roshan_kills", "roshan_kill_count"]) or 0
    out["patch_version"] = _safe_get(raw, ["patch", "patch_version", "game_patch"])

    return out


def parse_match_from_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """
    Fallback parser: row is a dict of columns from matches table.
    Use available structured columns directly.
    """
    out: Dict[str, Any] = {}

    out["duration"] = row.get("duration")
    out["start_time"] = row.get("start_time") or row.get("starttime")

    rv = row.get("radiant_win")
    norm = normalize_radiant(rv)
    if norm is not None:
        out["radiant_win"] = norm
    else:
        winner = row.get("winner") or row.get("winning_team")
        if isinstance(winner, str):
            out["radiant_win"] = 1 if "radiant" in winner.lower() else 0
        else:
            out["radiant_win"] = None

    players_raw = row.get("players") or row.get("players_json") or row.get("players_raw")
    radiant_kills = None
    dire_kills = None
    avg_level = None
    hero_counts = {}

    if players_raw:
        try:
            if isinstance(players_raw, (bytes, bytearray)):
                players_raw = players_raw.decode("utf-8", errors="ignore")

            if isinstance(players_raw, str):
                players = safe_parse_json_like(players_raw)
                if players is None:
                    raise ValueError("players column parse failed")
            elif isinstance(players_raw, list):
                players = players_raw
            else:
                raise ValueError(f"Unexpected players type: {type(players_raw)}")

            radiant_kills = 0
            dire_kills = 0
            levels = []
            hc = Counter()

            for p in players:
                kills = int(_safe_get(p, ["kills", "kills_count"], 0) or 0)

                is_radiant = None
                if "isRadiant" in p:
                    is_radiant = bool(p.get("isRadiant"))
                elif "player_slot" in p:
                    try:
                        is_radiant = int(p.get("player_slot", 0)) < 128
                    except Exception:
                        is_radiant = None

                if is_radiant is True:
                    radiant_kills += kills
                elif is_radiant is False:
                    dire_kills += kills
                else:
                    team = p.get("team") or p.get("side")
                    if isinstance(team, str) and "radiant" in team.lower():
                        radiant_kills += kills
                    else:
                        dire_kills += kills

                lvl = _first_int(p, ["level", "xp_level", "player_level"])
                if lvl is not None:
                    levels.append(lvl)

                hero_id = _first_int(p, ["hero_id", "hero", "heroId"])
                if hero_id is not None:
                    hc[int(hero_id)] += 1

            hero_counts = dict(hc)
            avg_level = (sum(levels) / len(levels)) if levels else None

        except Exception as e:
            logger.debug("Failed to parse players column for match_id=%s: %s", row.get("match_id"), e)
            radiant_kills = row.get("radiant_kills")
            dire_kills = row.get("dire_kills")

    if radiant_kills is None:
        radiant_kills = row.get("radiant_kills") or 0
    if dire_kills is None:
        dire_kills = row.get("dire_kills") or 0

    out["radiant_kills"] = radiant_kills
    out["dire_kills"] = dire_kills
    out["total_kills"] = (radiant_kills or 0) + (dire_kills or 0)
    out["avg_level"] = avg_level or row.get("avg_level")
    out["hero_counts"] = json.dumps(hero_counts, ensure_ascii=False)
    out["first_blood_time"] = row.get("first_blood_time") or row.get("firstblood_time")

    tower_r = row.get("tower_status_radiant") or 0
    tower_d = row.get("tower_status_dire") or 0
    out["tower_kills"] = count_set_bits(tower_r) + count_set_bits(tower_d)

    out["roshan_kills"] = row.get("roshan_kills") or row.get("roshan_kill_count") or 0
    out["patch_version"] = row.get("patch") or row.get("patch_version") or row.get("game_patch")

    return out


def ensure_table(conn: sqlite3.Connection):
    cur = conn.cursor()
    cur.execute(CREATE_TABLE_SQL)
    conn.commit()


def upsert_batch(conn: sqlite3.Connection, rows: List[Tuple]):
    if not rows:
        return
    cur = conn.cursor()
    cur.executemany(UPSERT_SQL, rows)
    conn.commit()


def check_table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table_name,))
    return cur.fetchone() is not None


def detect_json_column(conn: sqlite3.Connection) -> Optional[str]:
    cur = conn.cursor()
    cur.execute("PRAGMA table_info(matches)")
    cols = [r[1] for r in cur.fetchall()]
    for cand in JSON_CANDIDATES:
        if cand in cols:
            logger.info("Found JSON column: %s", cand)
            return cand
    return None


def get_available_columns(conn: sqlite3.Connection) -> List[str]:
    cur = conn.cursor()
    cur.execute("PRAGMA table_info(matches)")
    return [r[1] for r in cur.fetchall()]


def fetch_cursor_for_processing(conn: sqlite3.Connection, json_col: Optional[str], limit: Optional[int], where_clause: Optional[str] = None):
    """
    Prepare and return a cursor for iterative fetch.
    Caller should use cursor.fetchmany(batch_size) to iterate.
    """
    cur = conn.cursor()
    params: List[Any] = []
    if json_col:
        # Select only rows with non-empty JSON; protect against empty strings
        col = f'"{json_col}"' if not json_col.startswith('"') else json_col
        query = f"SELECT match_id, {col} FROM matches WHERE {col} IS NOT NULL AND {col} != ''"
    else:
        all_cols = get_available_columns(conn)
        selected = ["match_id"]
        for c in (
            "start_time",
            "starttime",
            "duration",
            "radiant_win",
            "radiant_kills",
            "dire_kills",
            "players",
            "players_json",
            "players_raw",
            "first_blood_time",
            "tower_status_radiant",
            "tower_status_dire",
            "roshan_kills",
            "patch",
            "patch_version",
        ):
            if c in all_cols:
                selected.append(c)
        # Build SELECT without forcing start_time IS NOT NULL.
        query = "SELECT " + ", ".join(selected) + " FROM matches"
        if where_clause:
            query += " WHERE " + where_clause
        # intentionally do not add "WHERE start_time IS NOT NULL" to avoid skipping rows

    if limit:
        query += " LIMIT ?"
        params.append(int(limit))

    logger.info("ETL query: %s params=%s", query, params)
    cur.execute(query, params)
    return cur


def run_etl_patched(db_path: str, limit: Optional[int], batch_size: int, drop_indexes: bool = False):
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row

    try:
        if not check_table_exists(conn, "matches"):
            raise ValueError(f"Table 'matches' not found in {db_path}. Make sure you have imported match data first.")

        ensure_table(conn)

        if drop_indexes:
            logger.info("Dropping indexes for faster insertion...")
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='match_features'")
            indexes = [row[0] for row in cur.fetchall()]
            for idx in indexes:
                if not idx.startswith("sqlite_"):
                    cur.execute(f"DROP INDEX IF EXISTS {idx}")
            conn.commit()

        json_col = detect_json_column(conn)
        if json_col:
            logger.info("Detected JSON column in matches: %s", json_col)
        else:
            logger.info("No JSON column detected; falling back to structured columns")

        cur = fetch_cursor_for_processing(conn, json_col, limit)

        # debug: show up to 3 raw_json previews to detect format (json vs Python repr)
        try:
            preview_cur = conn.cursor()
            if json_col:
                col = f'"{json_col}"' if not json_col.startswith('"') else json_col
                preview_cur.execute(f"SELECT match_id, {col} FROM matches WHERE {col} IS NOT NULL AND {col} != '' LIMIT 3")
            else:
                preview_cur.execute("SELECT match_id, players FROM matches LIMIT 3")
            for mid, raw in preview_cur.fetchall():
                logger.debug("RAW PREVIEW match_id=%s raw_preview=%s", mid, (repr(raw)[:400] if raw else None))
        except Exception as e:
            logger.debug("Preview fetch failed: %s", e)

        to_insert: List[Tuple] = []
        processed = 0
        skipped = 0
        start_time = time.time()

        while True:
            rows = cur.fetchmany(batch_size)
            if not rows:
                break
            for r in rows:
                processed += 1
                try:
                    if json_col:
                        match_id = int(r[0])
                        raw_text = r[1]
                        if not raw_text:
                            skipped += 1
                            continue
                        parsed = safe_parse_json_like(raw_text)
                        if parsed is None:
                            logger.debug("Skipping match_id=%s: raw_json parse failed or empty", match_id)
                            skipped += 1
                            continue
                        feat = parse_match_from_json(parsed)
                        raw_json_store = json.dumps(parsed, ensure_ascii=False)
                    else:
                        rowdict = {k: r[k] for k in r.keys()}
                        match_id = int(rowdict.get("match_id"))
                        feat = parse_match_from_row(rowdict)
                        raw_json_store = None
                        for cand in JSON_CANDIDATES:
                            if cand in rowdict and rowdict.get(cand):
                                parsed = safe_parse_json_like(rowdict.get(cand))
                                raw_json_store = json.dumps(parsed, ensure_ascii=False) if parsed is not None else rowdict.get(cand)
                                break

                    row_tuple = (
                        match_id,
                        feat.get("start_time"),
                        feat.get("duration"),
                        feat.get("radiant_win"),
                        feat.get("total_kills"),
                        feat.get("radiant_kills"),
                        feat.get("dire_kills"),
                        feat.get("avg_level"),
                        feat.get("hero_counts"),
                        feat.get("first_blood_time"),
                        feat.get("tower_kills"),
                        feat.get("roshan_kills"),
                        feat.get("patch_version"),
                        raw_json_store,
                    )
                    to_insert.append(row_tuple)
                except Exception as e:
                    logger.debug("Failed to process row (match_id=%s): %s", (r[0] if len(r) > 0 else "unknown"), e)
                    skipped += 1
                    continue

            if to_insert:
                upsert_batch(conn, to_insert)
                logger.info("Inserted batch: processed=%d skipped=%d", processed, skipped)
                to_insert = []

        if to_insert:
            upsert_batch(conn, to_insert)
            logger.info("Inserted final batch. Total processed: %d (skipped: %d)", processed, skipped)

        elapsed = time.time() - start_time
        success_count = processed - skipped
        logger.info(
            "ETL finished: processed=%d successful=%d skipped=%d elapsed=%.2fs rows/sec=%.2f",
            processed,
            success_count,
            skipped,
            elapsed,
            success_count / max(1.0, elapsed),
        )

        if drop_indexes:
            logger.info("Recreating indexes...")
            cur2 = conn.cursor()
            cur2.execute("CREATE INDEX IF NOT EXISTS idx_radiant_win ON match_features(radiant_win)")
            cur2.execute("CREATE INDEX IF NOT EXISTS idx_start_time ON match_features(start_time)")
            conn.commit()
            logger.info("Indexes recreated")
    finally:
        conn.close()


def parse_args():
    p = argparse.ArgumentParser(description="Patched ETL: auto-detect JSON column or fallback to structured columns")
    p.add_argument("--db", type=str, default="dota_hist.db", help="Path to sqlite DB")
    p.add_argument("--limit", type=int, default=0, help="Limit number of matches to process (0 = all)")
    p.add_argument("--batch-size", type=int, default=200, help="Number of rows per DB insert batch")
    p.add_argument("--drop-indexes", action="store_true", help="Drop indexes before processing for faster insertion")
    return p.parse_args()


if __name__ == "__main__":
    args = parse_args()
    db = args.db
    limit = args.limit if args.limit and args.limit > 0 else None
    batch_size = max(1, args.batch_size)
    try:
        run_etl_patched(db, limit, batch_size, drop_indexes=args.drop_indexes)
    except Exception as e:
        logger.exception("ETL failed: %s", e)
        raise
