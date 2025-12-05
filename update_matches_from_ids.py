# update_matches_from_ids.py
# -*- coding: utf-8 -*-
import json
import os
import sqlite3
import logging
from typing import List
from historical_db import init_clients, update_db_with_matches_parallel

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
logger = logging.getLogger("update_matches_from_ids")

IDS_FILE = "dry_run_ids.json"
DB_PATH = "dota_hist.db"
BATCH_SIZE = 200
MAX_WORKERS = 6
PARALLEL_FIRST = True  # set False to avoid secondary calls

def load_ids(path: str) -> List[int]:
    if not os.path.exists(path):
        logger.error("IDs file not found: %s", path)
        return []
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def filter_new_ids(ids: List[int], db_path: str = DB_PATH) -> List[int]:
    if not os.path.exists(db_path):
        logger.warning("DB not found; treating all ids as new")
        return ids
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    existing = set()
    CHUNK = 1000
    for i in range(0, len(ids), CHUNK):
        chunk = ids[i:i+CHUNK]
        placeholders = ",".join("?" for _ in chunk)
        cur.execute(f"SELECT match_id FROM matches WHERE match_id IN ({placeholders})", chunk)
        for row in cur.fetchall():
            existing.add(row[0])
    conn.close()
    new = [mid for mid in ids if mid not in existing]
    return new

def chunk_list(lst: List[int], size: int):
    for i in range(0, len(lst), size):
        yield lst[i:i+size]

def main():
    ids = load_ids(IDS_FILE)
    if not ids:
        logger.error("No ids to process; exiting")
        return
    logger.info("Loaded %d ids from %s", len(ids), IDS_FILE)

    new_ids = filter_new_ids(ids, DB_PATH)
    logger.info("Filtered %d new ids (will process)", len(new_ids))

    if not new_ids:
        logger.info("No new matches to update.")
        return

    init_clients(parallel_first=PARALLEL_FIRST)

    # Process in batches to avoid huge parallel jobs
    for batch in chunk_list(new_ids, BATCH_SIZE):
        logger.info("Processing batch %d..%d (%d ids)", batch[0], batch[-1], len(batch))
        update_db_with_matches_parallel(batch, db=DB_PATH, max_workers=MAX_WORKERS, parallel_first=PARALLEL_FIRST)

    logger.info("Update finished. Processed %d new matches.", len(new_ids))

if __name__ == "__main__":
    main()