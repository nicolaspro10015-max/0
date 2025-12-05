#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Fill NULL durations in match_features with median(duration) per patch_version.
Usage:
  python fill_duration_by_patch.py --db dota_hist.db [--no-backup] [--dry-run]
"""

import sqlite3
import argparse
import shutil
import time
from pathlib import Path
from statistics import median
from collections import defaultdict

def backup_db(db_path: Path) -> Path:
    ts = time.strftime("%Y%m%d%H%M%S")
    dst = db_path.with_name(db_path.stem + f".backup.{ts}" + db_path.suffix)
    shutil.copy2(db_path, dst)
    print(f"Backup created: {dst}")
    return dst

def ensure_flag_columns(conn: sqlite3.Connection):
    cur = conn.cursor()
    cur.execute("PRAGMA table_info(match_features)")
    cols = [r[1] for r in cur.fetchall()]
    if "duration_missing_before_fill" not in cols:
        cur.execute("ALTER TABLE match_features ADD COLUMN duration_missing_before_fill INTEGER DEFAULT 0")
        print("Added column: duration_missing_before_fill")
    if "duration_filled_from_patch" not in cols:
        cur.execute("ALTER TABLE match_features ADD COLUMN duration_filled_from_patch TEXT DEFAULT NULL")
        print("Added column: duration_filled_from_patch")
    conn.commit()

def compute_patch_medians(conn: sqlite3.Connection):
    cur = conn.cursor()
    # collect durations grouped by patch_version
    cur.execute("SELECT patch_version, duration FROM match_features WHERE duration IS NOT NULL AND patch_version IS NOT NULL")
    rows = cur.fetchall()
    groups = defaultdict(list)
    for pv, d in rows:
        if pv is None:
            continue
        try:
            groups[str(pv)].append(int(d))
        except Exception:
            continue
    medians = {}
    for pv, vals in groups.items():
        if vals:
            medians[pv] = int(round(median(vals)))
    # global median fallback
    cur.execute("SELECT duration FROM match_features WHERE duration IS NOT NULL")
    all_vals = [r[0] for r in cur.fetchall() if r[0] is not None]
    if not all_vals:
        raise RuntimeError("No non-null duration values found to compute global median.")
    global_med = int(round(median(all_vals)))
    return medians, global_med

def show_counts(conn, label):
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM match_features")
    total = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM match_features WHERE duration IS NULL")
    missing = cur.fetchone()[0]
    print(f"{label}: total_rows={total}, missing_duration={missing}")

def fill_durations(conn, medians, global_med, dry_run=False):
    cur = conn.cursor()
    # mark missing rows
    cur.execute("UPDATE match_features SET duration_missing_before_fill = 1 WHERE duration IS NULL")
    conn.commit()
    cur.execute("SELECT COUNT(*) FROM match_features WHERE duration_missing_before_fill = 1")
    marked = cur.fetchone()[0]
    print(f"Rows marked as missing before fill: {marked}")

    if dry_run:
        print("Dry run: no updates performed.")
        return

    # Update per patch
    updated_total = 0
    for pv, med in medians.items():
        cur.execute("UPDATE match_features SET duration = ?, duration_filled_from_patch = ? WHERE duration IS NULL AND patch_version = ?",
                    (med, pv, pv))
        updated = cur.rowcount
        updated_total += updated
        print(f"Patch {pv}: filled {updated} rows with median {med}")

    # Fill remaining NULLs with global median
    cur.execute("UPDATE match_features SET duration = ?, duration_filled_from_patch = ? WHERE duration IS NULL",
                (global_med, "global_median"))
    remaining_updated = cur.rowcount
    updated_total += remaining_updated
    conn.commit()
    print(f"Filled remaining {remaining_updated} rows with global median {global_med}")
    print(f"Total rows updated: {updated_total}")

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--db", type=str, default="dota_hist.db")
    p.add_argument("--no-backup", action="store_true", help="Do not create DB backup")
    p.add_argument("--dry-run", action="store_true", help="Do not perform updates, only report medians and counts")
    args = p.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print("DB not found:", db_path)
        return

    if not args.no_backup:
        backup_db(db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        show_counts(conn, "Before")
        ensure_flag_columns(conn)
        medians, global_med = compute_patch_medians(conn)
        print("Computed medians per patch (sample up to 10):")
        for i, (pv, m) in enumerate(sorted(medians.items(), key=lambda x: x[0])):
            if i >= 10:
                break
            print(f"  {pv}: {m}")
        print("Global median:", global_med)
        fill_durations(conn, medians, global_med, dry_run=args.dry_run)
        show_counts(conn, "After")
    finally:
        conn.close()

if __name__ == "__main__":
    main()