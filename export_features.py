#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
export_features.py - FIXED, ENGLISH VERSION WITH DRY-RUN

Export match_features from SQLite to Parquet and CSV with robust validation,
safe handling of edge cases, and an option to fill missing `radiant_win`
values from the stored `raw_json`.

Usage examples:
  # normal export (no filling)
  python export_features.py --db dota_hist.db

  # fill missing radiant_win in-memory and write outputs (no DB update)
  python export_features.py --db dota_hist.db --fill-from-json

  # dry-run: show how many would be filled and examples, do not write files or update DB
  python export_features.py --db dota_hist.db --fill-from-json --dry-run

  # fill and update DB (make a backup first!)
  python export_features.py --db dota_hist.db --fill-from-json --update-db
"""
import argparse
import sqlite3
import pandas as pd
import numpy as np
import json
from pathlib import Path
import sys
import traceback
import io

# Safe stdout/stderr wrapper to avoid UnicodeEncodeError on Windows consoles
try:
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')
except Exception:
    pass


def load_df(db_path: str, limit: int = 0, chunksize: int = 0) -> pd.DataFrame:
    db_file = Path(db_path)
    if not db_file.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")
    if db_file.stat().st_size == 0:
        raise ValueError(f"Database is empty: {db_path}")

    conn = sqlite3.connect(str(db_file))
    try:
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='match_features'"
            )
            if cursor.fetchone() is None:
                raise ValueError(f"Table 'match_features' not found in {db_path}")
        finally:
            cursor.close()

        base_query = "SELECT * FROM match_features"
        if limit and limit > 0:
            query = base_query + " LIMIT ?"
            params = (int(limit),)
        else:
            query = base_query
            params = None

        if chunksize and chunksize > 0:
            chunks = []
            for chunk in pd.read_sql_query(query, conn, params=params, chunksize=int(chunksize)):
                chunks.append(chunk)
                if limit and sum(len(c) for c in chunks) >= limit:
                    break
            if not chunks:
                df = pd.DataFrame()
            else:
                df = pd.concat(chunks, ignore_index=True)
                if limit and len(df) > limit:
                    df = df.iloc[:limit]
        else:
            df = pd.read_sql_query(query, conn, params=params)

        if df.empty:
            print("WARNING: No rows found in match_features table!")

        return df
    finally:
        conn.close()


def extract_radiant_from_raw(raw):
    """
    Safely extract 'radiant_win' from raw_json field.
    Accepts dicts or JSON strings. Returns None if not found or parse error.
    Normalizes to 0/1 integers.
    """
    if raw is None:
        return None
    try:
        if isinstance(raw, str):
            raw = raw.strip()
            if raw == "":
                return None
            parsed = json.loads(raw)
        elif isinstance(raw, dict):
            parsed = raw
        else:
            return None

        val = parsed.get('radiant_win')
        if val is None:
            for alt in ('radiant_victory', 'radiant_win_bool', 'winner'):
                if alt in parsed:
                    val = parsed.get(alt)
                    break

        if isinstance(val, bool):
            return int(val)
        if isinstance(val, (int, float)):
            if np.isnan(val):
                return None
            return int(val)
        if isinstance(val, str):
            v = val.strip().lower()
            if v in ('true', '1', 'yes'):
                return 1
            if v in ('false', '0', 'no'):
                return 0
        return None
    except Exception:
        return None


def analyze_fill_candidates(df: pd.DataFrame):
    """
    Return (num_missing, num_extractable, sample_list, value_counts)
    sample_list: up to 10 tuples (match_id, extracted_value)
    """
    if 'raw_json' not in df.columns:
        return 0, 0, [], {}

    missing_mask = df['radiant_win'].isnull() | df['radiant_win'].apply(lambda x: x is None)
    missing_idx = df.index[missing_mask]
    num_missing = int(missing_mask.sum())
    if num_missing == 0:
        return 0, 0, [], {}

    extracted = df.loc[missing_idx, 'raw_json'].apply(extract_radiant_from_raw)
    can_fill_mask = extracted.notnull()
    num_extractable = int(can_fill_mask.sum())

    # sample up to 10 examples
    sample = []
    for idx in extracted[can_fill_mask].index[:10]:
        sample.append((int(df.at[idx, 'match_id']), int(extracted.at[idx])))

    # value counts among extracted (0/1)
    vc = extracted.value_counts(dropna=True).to_dict()

    return num_missing, num_extractable, sample, vc


def fill_radiant_from_raw(df: pd.DataFrame, update_db: bool = False, db_path: str = None):
    """
    Fill missing radiant_win in the DataFrame from raw_json.
    If update_db is True and db_path provided, update the SQLite table in-place.
    Returns number of filled rows.
    """
    if 'raw_json' not in df.columns:
        print("No raw_json column present; nothing to fill.")
        return 0

    missing_mask = df['radiant_win'].isnull() | df['radiant_win'].apply(lambda x: x is None)
    if not missing_mask.any():
        print("No missing radiant_win values to fill.")
        return 0

    extracted = df.loc[missing_mask, 'raw_json'].apply(extract_radiant_from_raw)
    can_fill_mask = extracted.notnull()
    num_can_fill = int(can_fill_mask.sum())
    if num_can_fill == 0:
        print("Could not extract any radiant_win values from raw_json.")
        return 0

    df.loc[extracted[can_fill_mask].index, 'radiant_win'] = extracted[can_fill_mask].astype(int)
    print(f"Filled {num_can_fill} radiant_win values from raw_json in-memory.")

    if update_db:
        if not db_path:
            raise ValueError("db_path must be provided when update_db=True")
        conn = sqlite3.connect(str(db_path))
        try:
            cur = conn.cursor()
            updated = 0
            # update in batches to avoid huge transactions; here simple loop
            for idx in extracted[can_fill_mask].index:
                match_id = df.at[idx, 'match_id']
                val = int(df.at[idx, 'radiant_win'])
                try:
                    cur.execute("UPDATE match_features SET radiant_win = ? WHERE match_id = ?", (val, match_id))
                    updated += cur.rowcount if cur.rowcount is not None else 1
                except Exception:
                    pass
            conn.commit()
            print(f"Updated {updated} rows in the database (radiant_win).")
        finally:
            conn.close()

    return num_can_fill


def add_derived_features(df: pd.DataFrame) -> pd.DataFrame:
    if df is None:
        raise ValueError("Input dataframe is None")
    if len(df) == 0:
        print("WARNING: Empty dataframe, skipping feature engineering")
        return df.copy()

    df = df.copy()

    # TIME FEATURES
    if 'start_time' in df.columns:
        df['start_time_ts'] = pd.to_datetime(df['start_time'], unit='s', errors='coerce')
        df['hour_of_day'] = df['start_time_ts'].dt.hour.fillna(-1).astype(int)
        df['day_of_week'] = df['start_time_ts'].dt.dayofweek.fillna(-1).astype(int)
        df['is_weekend'] = df['day_of_week'].isin([5, 6]).astype(int)
    else:
        print("WARNING: 'start_time' column not found, filling defaults")
        df['hour_of_day'] = -1
        df['day_of_week'] = -1
        df['is_weekend'] = 0

    # DURATION FEATURES
    if 'duration' in df.columns:
        df['duration'] = pd.to_numeric(df['duration'], errors='coerce')
        df['duration_minutes'] = df['duration'] / 60.0
        df['log_duration'] = np.where(
            df['duration'].notnull() & (df['duration'] >= 0),
            np.log1p(df['duration']),
            np.nan
        )
        if 'duration_missing_before_fill' not in df.columns:
            df['duration_missing_before_fill'] = df['duration'].isnull().astype(int)
    else:
        print("WARNING: 'duration' column not found")
        df['duration_minutes'] = np.nan
        df['log_duration'] = np.nan
        df['duration_missing_before_fill'] = 0

    # KILL FEATURES
    has_radiant_kills = 'radiant_kills' in df.columns
    has_dire_kills = 'dire_kills' in df.columns
    has_total_kills = 'total_kills' in df.columns

    if has_radiant_kills and has_dire_kills:
        radiant = pd.to_numeric(df['radiant_kills'], errors='coerce').fillna(0)
        dire = pd.to_numeric(df['dire_kills'], errors='coerce').fillna(0)
        df['kill_diff'] = radiant - dire

        if not has_total_kills or df['total_kills'].isnull().any():
            df['total_kills'] = radiant + dire
        else:
            df['total_kills'] = pd.to_numeric(df['total_kills'], errors='coerce')

        duration_minutes = df['duration'] / 60.0 if 'duration' in df.columns else pd.Series(np.nan, index=df.index)
        df['kill_rate_per_min'] = np.where(
            (duration_minutes > 0) & df['total_kills'].notnull(),
            df['total_kills'] / duration_minutes,
            np.nan
        )
    else:
        print("WARNING: 'radiant_kills' or 'dire_kills' not found")
        df['kill_diff'] = 0
        if not has_total_kills:
            df['total_kills'] = 0
        df['kill_rate_per_min'] = np.nan

    # HERO COUNTS
    if 'hero_counts' in df.columns:
        if pd.api.types.is_numeric_dtype(df['hero_counts']):
            df['hero_counts_present'] = df['hero_counts'].notnull().astype(int)
        else:
            df['hero_counts_present'] = (
                df['hero_counts'].notnull() &
                (df['hero_counts'].astype(str).str.strip() != '')
            ).astype(int)
    else:
        df['hero_counts_present'] = 0

    # VALIDATION
    critical_columns = ['radiant_win', 'match_id']
    missing_critical = [col for col in critical_columns if col not in df.columns]
    if missing_critical:
        print(f"WARNING: Missing critical columns: {missing_critical}")

    if 'radiant_win' in df.columns:
        null_count = df['radiant_win'].isnull().sum()
        if null_count > 0:
            print(f"WARNING: {null_count}/{len(df)} rows have null radiant_win")

    numeric_cols = ['duration_minutes', 'log_duration', 'total_kills', 'kill_rate_per_min', 'avg_level']
    for c in numeric_cols:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors='coerce')

    return df


def write_outputs(df: pd.DataFrame, out_parquet: str, out_csv: str, write_parquet: bool, write_csv: bool):
    if not write_parquet and not write_csv:
        print("WARNING: Both --no-parquet and --no-csv specified, nothing to write!")
        return

    if write_parquet and out_parquet:
        out_dir = Path(out_parquet).parent
    elif write_csv and out_csv:
        out_dir = Path(out_csv).parent
    else:
        out_dir = Path("data")
    out_dir.mkdir(parents=True, exist_ok=True)

    files_written = []

    if write_parquet and out_parquet:
        try:
            try:
                import pyarrow  # noqa: F401
                engine = 'pyarrow'
            except Exception:
                engine = None

            if engine is None:
                raise ImportError("pyarrow is not installed")

            df.to_parquet(out_parquet, index=False, engine=engine)
            file_size = Path(out_parquet).stat().st_size / (1024 * 1024)
            print(f"Wrote Parquet: {out_parquet} ({file_size:.2f} MB)")
            files_written.append(out_parquet)
        except ImportError as ie:
            print(f"ERROR: {ie}. Install with: pip install pyarrow")
            print("Falling back to CSV only...")
            write_csv = True
        except Exception as e:
            print(f"ERROR writing Parquet: {e}")

    if write_csv and out_csv:
        try:
            df.to_csv(out_csv, index=False)
            file_size = Path(out_csv).stat().st_size / (1024 * 1024)
            print(f"Wrote CSV: {out_csv} ({file_size:.2f} MB)")
            files_written.append(out_csv)
        except Exception as e:
            print(f"ERROR writing CSV: {e}")

    if files_written:
        print(f"\nExport complete: {len(df)} rows, {len(df.columns)} columns")
        print(f"Files: {', '.join(files_written)}")
    else:
        print("\nNo files were written!")


def parse_args():
    p = argparse.ArgumentParser(description="Export match features from SQLite to Parquet/CSV")
    p.add_argument("--db", type=str, default="dota_hist.db", help="Path to SQLite database")
    p.add_argument("--out", type=str, default="data/match_features.parquet", help="Parquet output path")
    p.add_argument("--csv", type=str, default="data/match_features.csv", help="CSV output path")
    p.add_argument("--limit", type=int, default=0, help="Limit rows for quick test (0 = all)")
    p.add_argument("--no-parquet", action="store_true", help="Do not write Parquet")
    p.add_argument("--no-csv", action="store_true", help="Do not write CSV")
    p.add_argument("--chunksize", type=int, default=0, help="Read DB in chunks of N rows (0 = no chunking)")
    p.add_argument("--fill-from-json", action="store_true", help="Fill missing radiant_win from raw_json in-memory")
    p.add_argument("--update-db", action="store_true", help="If used with --fill-from-json, update the SQLite DB in-place")
    p.add_argument("--dry-run", action="store_true", help="When used with --fill-from-json, show what would be filled and examples without writing or updating DB")
    return p.parse_args()


def main():
    args = parse_args()

    print("=" * 60)
    print("EXPORT MATCH FEATURES")
    print("=" * 60)
    print(f"Database: {args.db}")
    print(f"Limit: {args.limit if args.limit > 0 else 'None (all rows)'}")
    print(f"Chunksize: {args.chunksize if args.chunksize > 0 else 'No chunking'}")
    print()

    try:
        df = load_df(args.db, limit=args.limit, chunksize=args.chunksize)
        print(f"Loaded {len(df)} rows from database")
        print(f"Columns ({len(df.columns)}): {list(df.columns)}")

        if args.fill_from_json:
            num_missing, num_extractable, sample, vc = analyze_fill_candidates(df)
            print(f"\nDry-run analysis: missing radiant_win = {num_missing}, extractable from raw_json = {num_extractable}")
            if num_extractable > 0:
                print("Sample extracted values (up to 10):")
                for mid, val in sample:
                    print(f"  match_id={mid} -> radiant_win={val}")
                print("Extracted value counts:", vc)
            else:
                print("No extractable values found in raw_json.")

            if args.dry_run:
                print("\nDry-run mode: exiting without writing files or updating DB.")
                return 0

            # If not dry-run, perform actual fill (in-memory and optionally update DB)
            filled = fill_radiant_from_raw(df, update_db=args.update_db, db_path=args.db if args.update_db else None)
            print(f"Fill-from-json: {filled} values filled in-memory")

        print("\nAdding derived features...")
        df = add_derived_features(df)
        print("Feature engineering complete")
        print(f"Final columns ({len(df.columns)}): {list(df.columns)}")

        if len(df) > 0:
            print("\nSample data (first 3 rows):")
            pd.set_option('display.max_columns', None)
            pd.set_option('display.width', None)
            print(df.head(3).to_string(index=False))

        print("\nWriting output files...")
        write_outputs(df, args.out, args.csv, not args.no_parquet, not args.no_csv)

        print("\n" + "=" * 60)
        print("SUMMARY")
        print("=" * 60)
        print(f"Success: Exported {len(df)} rows")
        if 'radiant_win' in df.columns:
            null_count = df['radiant_win'].isnull().sum()
            valid_count = len(df) - null_count
            print(f"Valid matches (non-null radiant_win): {valid_count}/{len(df)}")
            if valid_count > 0:
                try:
                    win_rate = pd.to_numeric(df['radiant_win'], errors='coerce').mean()
                    print(f"Radiant win rate: {win_rate*100:.1f}%")
                except Exception:
                    pass

    except Exception as e:
        print(f"\nERROR: {e}")
        traceback.print_exc()
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
