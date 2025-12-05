# historical_db.py
# -*- coding: utf-8 -*-
"""
Historical DB helpers: API client initialization, fetching matches, and DB update helpers.
This file includes an adaptive insert that inspects the DB schema before inserting.
"""
import os
import time
import json
import logging
import sqlite3
from typing import List, Dict, Any, Optional
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

# Try to import SpectralClient from local module; if not present, we'll fallback to a simple wrapper
try:
    from spectral_client import SpectralClient
except Exception:
    SpectralClient = None  # type: ignore

logger = logging.getLogger("historical_db")
logger.addHandler(logging.NullHandler())

# Database path used by other modules
DB_PATH = os.environ.get("DOTA_HIST_DB", "dota_hist.db")

# Globals for clients
_primary = None
_secondary = None
_parallel_first = False


# --- Simple OpenDota client wrapper (used as primary) ---
class OpenDotaClient:
    def __init__(self, base_url: str = "https://api.opendota.com/api", timeout: float = 10.0, max_retries: int = 3):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.session = requests.Session()
        # Configure urllib3 Retry via adapter to handle transient errors including 429
        try:
            from requests.adapters import HTTPAdapter
            from urllib3.util.retry import Retry
            retries = Retry(total=3, backoff_factor=1, status_forcelist=[429, 500, 502, 503, 504],
                            raise_on_status=False)
            adapter = HTTPAdapter(max_retries=retries)
            self.session.mount("https://", adapter)
            self.session.mount("http://", adapter)
        except Exception:
            pass

    def _build_url(self, path: str) -> str:
        return f"{self.base_url}/{path.lstrip('/')}"

    def get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        url = self._build_url(path)
        backoff = 1.0
        last_exc = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout)
                # Respect Retry-After header for 429
                if resp.status_code == 429:
                    ra = resp.headers.get("Retry-After")
                    try:
                        wait = float(ra) if ra is not None else backoff
                    except Exception:
                        wait = backoff
                    logger.warning("429 received; sleeping %s seconds for %s", wait, url)
                    time.sleep(wait + (0.1 * attempt))
                    backoff *= 2
                    last_exc = Exception("429 Too Many Requests")
                    continue
                resp.raise_for_status()
                try:
                    return resp.json()
                except ValueError:
                    return {}
            except Exception as e:
                last_exc = e
                logger.warning("OpenDota request failed (%s). Sleeping %ss (attempt %d/%d) for %s", e, backoff, attempt,
                               self.max_retries, url)
                time.sleep(backoff + (0.1 * attempt))
                backoff *= 2
                continue
        raise last_exc


# --- Initialization and helpers ---
def init_clients(parallel_first: bool = False):
    """
    Initialize primary (OpenDota) and secondary (Spectral) clients.
    Accepts environment variables PRIMARY_BASE and SPECTRAL_BASE to override defaults.
    """
    global _primary, _secondary, _parallel_first
    _parallel_first = bool(parallel_first)

    # Initialize primary
    try:
        primary_base = globals().get("PRIMARY_BASE") or os.environ.get("PRIMARY_BASE") or "https://api.opendota.com/api"
        _primary = OpenDotaClient(base_url=primary_base)
        logger.info("Primary client initialized (base_url=%s)", primary_base)
    except Exception:
        logger.exception("Failed to initialize primary API client")
        _primary = None

    # Initialize secondary (Spectral) if module available
    try:
        if SpectralClient is not None:
            spectral_base = globals().get("SPECTRAL_BASE") or os.environ.get(
                "SPECTRAL_BASE") or "https://stats.spectral.gg/lrg2/api"
            _secondary = SpectralClient(base_url=spectral_base, timeout=40, max_retries=4)
            logger.info("Spectral client initialized (base_url=%s)", spectral_base)
        else:
            _secondary = None
            logger.info("SpectralClient not available; continuing without secondary")
    except Exception:
        logger.exception("Failed to initialize Spectral client; continuing without secondary")
        _secondary = None

    logger.info("API clients initialized (parallel_first=%s)", _parallel_first)


def get_client():
    """
    Return primary client (OpenDota). Other code expects a 'get' method on this object.
    """
    global _primary
    if _primary is None:
        init_clients(parallel_first=_parallel_first)
    return _primary


# --- Fetching matches for a team ---
def _try_primary_fetch(team_id: int, days: int = 90, limit_per_call: int = 100) -> List[Dict[str, Any]]:
    """
    Try to fetch matches from primary (OpenDota).
    """
    client = get_client()
    if client is None:
        raise RuntimeError("Primary client is not initialized")
    params = {"limit": limit_per_call}
    path = f"teams/{team_id}/matches"
    data = client.get(path, params=params) or []
    if days:
        cutoff = int(time.time()) - int(days) * 24 * 3600
        filtered = []
        for m in data:
            st = m.get("start_time") or m.get("starttime") or m.get("start")
            try:
                if st and int(st) >= cutoff:
                    filtered.append(m)
            except Exception:
                filtered.append(m)
        return filtered
    return data


def _try_secondary_fetch(team_id: int, days: int = 90, limit_per_call: int = 100) -> List[Dict[str, Any]]:
    """
    Try to fetch matches from secondary (Spectral) if available and supports endpoint.
    """
    global _secondary
    if _secondary is None:
        return []
    endpoint = f"teams/{team_id}/matches"
    try:
        supports = getattr(_secondary, "supports_endpoint", lambda e: True)(endpoint)
        if not supports:
            logger.debug("Secondary client reports endpoint unsupported: %s", endpoint)
            return []
    except Exception:
        pass

    try:
        data = _secondary.get(endpoint, params={"limit": limit_per_call}) or []
        if days:
            cutoff = int(time.time()) - int(days) * 24 * 3600
            filtered = []
            for m in data:
                st = m.get("start_time") or m.get("starttime") or m.get("start")
                try:
                    if st and int(st) >= cutoff:
                        filtered.append(m)
                except Exception:
                    filtered.append(m)
            return filtered
        return data
    except Exception as e:
        logger.warning("Secondary fetch failed for team %s: %s", team_id, e)
        return []


def fetch_matches_for_team(team_id: int, days: int = 90, limit_per_call: int = 100) -> List[Dict[str, Any]]:
    """
    Fetch recent matches for a team. Tries primary first; if primary fails and secondary is available,
    tries secondary. Returns list of match dicts (may be empty).
    """
    try:
        matches = _try_primary_fetch(team_id, days=days, limit_per_call=limit_per_call)
        logger.debug("Fetched %d matches from primary for team %s", len(matches), team_id)
        return matches
    except Exception as e_primary:
        logger.warning("Primary fetch failed for team %s: %s", team_id, e_primary)
        try:
            matches = _try_secondary_fetch(team_id, days=days, limit_per_call=limit_per_call)
            logger.debug("Fetched %d matches from secondary for team %s", len(matches), team_id)
            return matches
        except Exception as e_secondary:
            logger.exception("Both primary and secondary fetch failed for team %s: %s / %s", team_id, e_primary,
                             e_secondary)
            return []


# --- Database helpers ---
def create_db(db_path: str = DB_PATH):
    """
    Create minimal schema for matches and player_matches if not exists.
    """
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS matches (
        match_id INTEGER PRIMARY KEY,
        start_time INTEGER,
        radiant_team_id INTEGER,
        dire_team_id INTEGER,
        radiant_win INTEGER,
        duration INTEGER,
        raw_json TEXT
    );
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS player_matches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        match_id INTEGER,
        account_id INTEGER,
        hero_id INTEGER,
        win INTEGER,
        raw_json TEXT,
        FOREIGN KEY(match_id) REFERENCES matches(match_id)
    );
    """)
    conn.commit()
    conn.close()
    logger.info("Database schema ensured at %s", db_path)


def _insert_match_stub(match: Dict[str, Any], db_path: str = DB_PATH):
    """
    Adaptive insert that inspects the existing 'matches' table columns and inserts only
    those columns that are present. This avoids OperationalError when the DB schema
    differs between environments.

    FIX: Now correctly extracts and saves radiant_win field!
    """
    try:
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()

        match_id = int(match.get("match_id") or match.get("matchId") or match.get("id"))
        start_time = match.get("start_time") or match.get("starttime") or None
        radiant = match.get("radiant_team_id") or match.get("radiant_team") or None
        dire = match.get("dire_team_id") or match.get("dire_team") or None
        duration = match.get("duration") or match.get("game_duration") or None

        # ✅ FIX: Extract radiant_win field
        radiant_win = match.get("radiant_win")
        # Handle different possible formats: boolean, integer, string
        if radiant_win is not None:
            if isinstance(radiant_win, bool):
                radiant_win = 1 if radiant_win else 0
            elif isinstance(radiant_win, str):
                radiant_win = 1 if radiant_win.lower() in ('true', '1', 'yes') else 0
            else:
                try:
                    radiant_win = int(radiant_win)
                except (ValueError, TypeError):
                    radiant_win = None

        raw = json.dumps(match, ensure_ascii=False)

        # Inspect existing columns in the matches table
        cur.execute("PRAGMA table_info(matches)")
        cols = [row[1] for row in cur.fetchall()]  # row[1] is column name

        insert_cols = []
        insert_vals = []

        # Always include match_id if present
        if "match_id" in cols:
            insert_cols.append("match_id")
            insert_vals.append(match_id)

        if "start_time" in cols:
            insert_cols.append("start_time")
            insert_vals.append(start_time)

        if "radiant_team_id" in cols:
            insert_cols.append("radiant_team_id")
            insert_vals.append(radiant)

        if "dire_team_id" in cols:
            insert_cols.append("dire_team_id")
            insert_vals.append(dire)

        # ✅ FIX: Insert radiant_win if column exists
        if "radiant_win" in cols:
            insert_cols.append("radiant_win")
            insert_vals.append(radiant_win)

        if "duration" in cols:
            insert_cols.append("duration")
            insert_vals.append(duration)

        if "raw_json" in cols:
            insert_cols.append("raw_json")
            insert_vals.append(raw)

        if not insert_cols:
            logger.warning("No known columns to insert into matches table; skipping insert for %s", match_id)
            return

        placeholders = ",".join("?" for _ in insert_vals)
        cols_sql = ",".join(insert_cols)
        sql = f"INSERT OR IGNORE INTO matches ({cols_sql}) VALUES ({placeholders})"
        cur.execute(sql, insert_vals)
        conn.commit()
    except Exception as e:
        logger.exception("Failed to insert match %s: %s", match.get("match_id") or match.get("id"), e)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def update_db_with_matches_parallel(match_ids: List[int], db: str = DB_PATH, max_workers: int = 6,
                                    parallel_first: bool = False):
    """
    Placeholder implementation: for each match_id, attempt to fetch minimal match info from primary (or secondary)
    and insert into DB using _insert_match_stub. This function is intentionally conservative and can be replaced
    with a more complete match-details fetcher.
    """
    if not match_ids:
        logger.info("No match ids provided to update_db_with_matches_parallel")
        return

    init_clients(parallel_first=parallel_first)
    logger.info("Starting update for %d matches (workers=%d)", len(match_ids), max_workers)

    def _process(mid: int):
        try:
            client = get_client()
            if client:
                data = client.get(f"matches/{mid}", params=None) or {}
                if data:
                    data_wrapped = data.copy()
                    data_wrapped["match_id"] = mid
                    _insert_match_stub(data_wrapped, db_path=db)
                    return True
        except Exception as e:
            logger.debug("Primary match fetch failed for %s: %s", mid, e)

        try:
            if _secondary is not None:
                for path in (f"matches/{mid}", f"match/{mid}", f"matches/{mid}/summary"):
                    try:
                        if getattr(_secondary, "supports_endpoint", lambda e: True)(path):
                            data = _secondary.get(path, params=None) or {}
                            if data:
                                data_wrapped = data.copy()
                                data_wrapped["match_id"] = mid
                                _insert_match_stub(data_wrapped, db_path=db)
                                return True
                    except Exception:
                        continue
        except Exception:
            pass

        logger.debug("No details fetched for match %s; skipping insert", mid)
        return False

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(_process, mid): mid for mid in match_ids}
        completed = 0
        for fut in as_completed(futures):
            mid = futures[fut]
            try:
                ok = fut.result()
                completed += 1
                if completed % 100 == 0:
                    logger.info("Processed %d/%d matches", completed, len(match_ids))
            except Exception as e:
                logger.exception("Error processing match %s: %s", mid, e)

    logger.info("Finished processing %d matches", len(match_ids))


# --- Convenience: function to get list of top team ids from OpenDota (used by main.py) ---
def get_top_teams_from_primary(limit: int = 100) -> List[Dict[str, Any]]:
    client = get_client()
    if client is None:
        return []
    try:
        data = client.get("teams", params={"limit": limit}) or []
        return data
    except Exception as e:
        logger.warning("Failed to fetch teams from primary: %s", e)
        return []


# --- If module executed directly, create DB (useful for quick setup) ---
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    logger = logging.getLogger("historical_db")
    create_db(DB_PATH)
    logger.info("Created/verified DB at %s", DB_PATH)