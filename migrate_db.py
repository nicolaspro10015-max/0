# migrate_db.py
import sqlite3
import json
import os
import shutil
import time
from typing import Any, Dict, Tuple

DB = "dota_hist.db"
BACKUP = f"{DB}.pre_migration.{int(time.time())}.bak"

def backup_db():
    if not os.path.exists(DB):
        raise FileNotFoundError(f"DB not found: {DB}")
    shutil.copy2(DB, BACKUP)
    print("Backup created:", BACKUP)

def normalize_items_field(items_value: Any):
    if items_value is None:
        return json.dumps([])
    try:
        if isinstance(items_value, (dict, list)):
            return json.dumps(items_value)
        s = str(items_value).strip()
        if not s:
            return json.dumps([])
        try:
            parsed = json.loads(s)
            if isinstance(parsed, (list, dict)):
                return json.dumps(parsed)
        except Exception:
            pass
        parts = [p.strip() for p in s.split(",") if p.strip() != ""]
        out = []
        for p in parts:
            try:
                out.append(int(p))
            except Exception:
                out.append(p)
        return json.dumps(out)
    except Exception:
        return json.dumps([])

def migrate():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    try:
        cur.execute("PRAGMA foreign_keys=ON;")
        cur.execute("""
        CREATE TABLE IF NOT EXISTS player_matches_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            match_id INTEGER,
            account_id INTEGER,
            player_slot INTEGER,
            hero_id INTEGER,
            kills INTEGER, deaths INTEGER, assists INTEGER,
            gpm REAL, xpm REAL,
            win INTEGER,
            talents TEXT,
            items TEXT
        );
        """)
        conn.commit()

        cur.execute("SELECT * FROM player_matches")
        rows = cur.fetchall()
        groups = {}
        for r in rows:
            key = (r["match_id"], r["account_id"], r["player_slot"])
            def score(row):
                s = 0
                for col in ("hero_id","kills","deaths","assists","gpm","xpm","win","talents","items"):
                    if row[col] is not None and row[col] != "":
                        s += 1
                return s
            if key not in groups:
                groups[key] = r
            else:
                if score(r) > score(groups[key]):
                    groups[key] = r

        print(f"Found {len(rows)} player_matches rows, {len(groups)} unique keys after dedup grouping.")

        inserted = 0
        for key, row in groups.items():
            items_norm = normalize_items_field(row["items"])
            talents_val = row["talents"] if row["talents"] is not None else "[]"
            try:
                if isinstance(talents_val, (list, dict)):
                    talents_json = json.dumps(talents_val)
                else:
                    parsed = json.loads(talents_val)
                    talents_json = json.dumps(parsed)
            except Exception:
                try:
                    parts = [p.strip() for p in str(talents_val).split(",") if p.strip() != ""]
                    talents_json = json.dumps(parts)
                except Exception:
                    talents_json = json.dumps([])

            cur.execute("""
            INSERT INTO player_matches_new(match_id, account_id, player_slot, hero_id, kills, deaths, assists, gpm, xpm, win, talents, items)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                row["match_id"], row["account_id"], row["player_slot"], row["hero_id"],
                row["kills"], row["deaths"], row["assists"], row["gpm"], row["xpm"],
                row["win"], talents_json, items_norm
            ))
            inserted += 1
        conn.commit()
        print("Inserted deduped rows into player_matches_new:", inserted)

        cur.execute("ALTER TABLE player_matches RENAME TO player_matches_old;")
        cur.execute("ALTER TABLE player_matches_new RENAME TO player_matches;")
        conn.commit()
        print("Swapped tables. Old table renamed to player_matches_old.")

        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_pm_match_account_slot ON player_matches(match_id, account_id, player_slot);")
        conn.commit()
        print("Created unique index idx_pm_match_account_slot.")

        print("Running VACUUM. This may take a while.")
        cur.execute("VACUUM;")
        conn.commit()
        print("VACUUM completed.")

    except Exception as e:
        conn.rollback()
        print("Migration failed, rolling back. Error:", e)
        raise
    finally:
        conn.close()

        

if __name__ == "__main__":
    print("Starting migration")
    backup_db()
    migrate()
    print("Migration finished. Please verify results before deleting backup:", BACKUP)