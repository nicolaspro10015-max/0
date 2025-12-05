"""
opendota_client.py

Robust OpenDota HTTP client with:
 - retry + exponential backoff
 - 429 (rate-limit) handling (reads Retry-After)
 - optional Redis/file cache (uses cache.load_json / cache.save_json if available)
 - helper methods for common endpoints: get_match, get_team_matches, get
 - configurable timeouts and retry/backoff policy
"""

from typing import Optional, Dict, Any, List
import requests
import time
import os
import json
import logging
from urllib.parse import urljoin

logger = logging.getLogger("opendota_client")
logger.setLevel(logging.INFO)

OPENDOTA_BASE = "https://api.opendota.com/api/"

# Try to use existing cache helper if present (simple interface: load_json(key) / save_json(key, obj))
_cache_module = None
try:
    import cache as cache_module  # optional user-provided cache wrapper
    _cache_module = cache_module
except Exception:
    _cache_module = None

class OpenDotaClient:
    def __init__(
        self,
        base_url: str = OPENDOTA_BASE,
        timeout: int = 60,
        retries: int = 5,
        backoff_factor: float = 1.5,
        status_forcelist: Optional[List[int]] = None,
        cache_enabled: bool = True,
        cache_path: str = "data/cache",
        headers: Optional[Dict[str,str]] = None,
        session: Optional[requests.Session] = None
    ):
        """
        :param base_url: base API URL (ends with /)
        :param timeout: per-request timeout in seconds
        :param retries: number of total attempts (initial + retries-1)
        :param backoff_factor: base for exponential backoff (sleep = backoff_factor * (2 ** attempt))
        :param status_forcelist: HTTP status codes that should trigger a retry (default includes 429,5xx)
        :param cache_enabled: use filesystem cache (and optional cache module)
        :param cache_path: directory for file cache
        :param headers: default headers (e.g., API key)
        :param session: optionally pass a configured requests.Session
        """
        self.base_url = base_url if base_url.endswith("/") else base_url + "/"
        self.timeout = timeout
        self.retries = max(1, int(retries))
        self.backoff_factor = float(backoff_factor)
        self.cache_enabled = bool(cache_enabled)
        self.cache_path = cache_path
        os.makedirs(self.cache_path, exist_ok=True)
        self.session = session or requests.Session()
        self.default_headers = headers or {}
        # default status list: 429 and 5xx
        if status_forcelist is None:
            self.status_forcelist = {429, 500, 502, 503, 504}
        else:
            self.status_forcelist = set(status_forcelist)

    # ---------- cache helpers ----------
    def _cache_key_for(self, method: str, endpoint: str, params: Optional[Dict]=None) -> str:
        # simple filename-safe key
        key = method.upper() + "__" + endpoint.strip("/").replace("/", "_")
        if params:
            try:
                key += "__" + "_".join(f"{k}-{v}" for k,v in sorted(params.items()))
            except Exception:
                key += "__params"
        return key

    def _load_from_cache(self, key: str):
        # prefer external cache module
        if _cache_module:
            try:
                v = _cache_module.load_json(key)
                if v:
                    return v
            except Exception:
                # fall through to file
                pass
        # file cache
        fn = os.path.join(self.cache_path, key + ".json")
        if os.path.exists(fn):
            try:
                with open(fn, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                try:
                    os.remove(fn)
                except Exception:
                    pass
        return None

    def _save_to_cache(self, key: str, obj):
        if _cache_module:
            try:
                return _cache_module.save_json(key, obj)
            except Exception:
                pass
        fn = os.path.join(self.cache_path, key + ".json")
        try:
            with open(fn, "w", encoding="utf-8") as f:
                json.dump(obj, f, default=str)
            return True
        except Exception:
            return False

    # ---------- low-level HTTP with retries ----------
    def _request_with_retries(self, method: str, url: str, params: Optional[Dict]=None, headers: Optional[Dict]=None) -> Dict[str, Any]:
        """
        Performs HTTP GET/POST with retries/backoff. Returns parsed JSON on success.
        Raises the last exception on total failure.
        """
        last_exc = None
        headers_final = {}
        headers_final.update(self.default_headers or {})
        if headers:
            headers_final.update(headers)

        for attempt in range(1, self.retries + 1):
            try:
                logger.debug(f"OpenDota request attempt {attempt} -> {url} params={params}")
                resp = self.session.request(method, url, params=params, headers=headers_final, timeout=self.timeout)
                status = resp.status_code
                # success
                if 200 <= status < 300:
                    try:
                        return resp.json()
                    except ValueError:
                        # not JSON
                        return {"_text": resp.text}
                # rate limit handling: 429
                if status == 429:
                    retry_after = None
                    try:
                        retry_after = int(resp.headers.get("Retry-After") or 0)
                    except Exception:
                        retry_after = None
                    if retry_after and retry_after > 0:
                        sleep = retry_after
                    else:
                        sleep = self.backoff_factor * (2 ** (attempt - 1))
                    logger.warning(f"OpenDota 429 rate limit. Sleeping {sleep}s (attempt {attempt}/{self.retries}) for {url}")
                    time.sleep(sleep)
                    last_exc = RuntimeError(f"429 rate limited (attempt {attempt})")
                    continue
                # server errors -> retry
                if status in self.status_forcelist:
                    # compute exponential backoff
                    sleep = self.backoff_factor * (2 ** (attempt - 1))
                    logger.warning(f"OpenDota server error {status}. Sleeping {sleep}s (attempt {attempt}/{self.retries}) for {url}")
                    time.sleep(sleep)
                    last_exc = RuntimeError(f"HTTP {status}")
                    continue
                # other 4xx errors: probably client issue: raise
                resp.raise_for_status()
            except requests.exceptions.RequestException as e:
                # network issue: backoff and retry
                sleep = self.backoff_factor * (2 ** (attempt - 1))
                logger.warning(f"OpenDota request exception: {e}. Sleeping {sleep}s (attempt {attempt}/{self.retries}) for {url}")
                time.sleep(sleep)
                last_exc = e
                continue
        # If we get here, exhausted retries
        logger.error(f"OpenDota request failed after {self.retries} attempts: {url} last_exc={last_exc}")
        raise last_exc or RuntimeError("OpenDota request failed")

    # ---------- public GET wrapper ----------
    def get(self, endpoint: str, params: Optional[Dict]=None, use_cache: Optional[bool]=None) -> Any:
        """
        Generic GET helper.
        :param endpoint: either full URL or endpoint path e.g. "/matches/123456" or "matches/123456"
        :param use_cache: override default caching; if None uses self.cache_enabled
        """
        # normalize endpoint to full URL
        if endpoint.startswith("http://") or endpoint.startswith("https://"):
            url = endpoint
            key_endpoint = endpoint.replace("://", "__").replace("/", "_")
        else:
            endpoint = endpoint.lstrip("/")
            url = urljoin(self.base_url, endpoint)
            key_endpoint = endpoint.replace("/", "_")
        use_cache = self.cache_enabled if use_cache is None else bool(use_cache)
        cache_key = self._cache_key_for("GET", key_endpoint, params)

        if use_cache:
            cached = self._load_from_cache(cache_key)
            if cached is not None:
                logger.debug(f"Cache hit: {cache_key}")
                return cached

        data = self._request_with_retries("GET", url, params=params)
        if use_cache:
            try:
                self._save_to_cache(cache_key, data)
            except Exception:
                pass
        return data

    # ---------- convenience endpoints ----------
    def get_match(self, match_id: int, use_cache: Optional[bool]=None) -> Dict[str, Any]:
        return self.get(f"matches/{int(match_id)}", use_cache=use_cache)

    def get_team_matches(self, team_id: int, params: Optional[Dict]=None, use_cache: Optional[bool]=None) -> List[Dict[str,Any]]:
        return self.get(f"teams/{int(team_id)}/matches", params=params or {"limit":1000}, use_cache=use_cache)

    def get_hero_stats(self, use_cache: Optional[bool]=None) -> List[Dict[str,Any]]:
        return param($m)
                           $indent = $m.Groups[1].Value
                           $clientcall = $m.Groups[2].Value
                           $args = $m.Groups[4].Value + $m.Groups[5].Value
                           # remove use_cache=... from args for fallback
                           $args_no_cache = [regex]::Replace($args, ',?\s*use_cache\s*=\s*[^,)\n]+', '')
                           $fallback = $clientcall -replace '\.get\(.+

    def get_bulk_matches(self, match_ids: List[int], parallel: int = 4, use_cache: Optional[bool]=None) -> Dict[int, Any]:
        """
        Fetch many match details with caching. This is sequential by default but uses smart caching to skip hits.
        For high performance you can call get_match in parallel from threads/processes; this helper does it sequentially.
        Returns dict match_id -> response (or error object)
        """
        out = {}
        for mid in match_ids:
            try:
                out[mid] = self.get_match(mid, use_cache=use_cache)
            except Exception as e:
                out[mid] = {"_error": str(e)}
        return out

    # ---------- helper to clear cache items ----------
    def clear_cache_for(self, endpoint: str, params: Optional[Dict]=None):
        key = self._cache_key_for("GET", endpoint.lstrip("/"), params)
        # clear via module
        if _cache_module:
            try:
                _cache_module.save_json(key, None)  # some modules interpret None as delete
            except Exception:
                pass
        fn = os.path.join(self.cache_path, key + ".json")
        try:
            if os.path.exists(fn):
                os.remove(fn)
                return True
        except Exception:
            pass
        return False
,''  # client name
                           $fallback_call = "$fallback.get($args_no_cache)"
                           return "$indent" + "try:`n$indent    $clientcall$args`n$indent" +
                                  "except TypeError:`n$indent    $fallback_call`n$indent"
                         

    def get_bulk_matches(self, match_ids: List[int], parallel: int = 4, use_cache: Optional[bool]=None) -> Dict[int, Any]:
        """
        Fetch many match details with caching. This is sequential by default but uses smart caching to skip hits.
        For high performance you can call get_match in parallel from threads/processes; this helper does it sequentially.
        Returns dict match_id -> response (or error object)
        """
        out = {}
        for mid in match_ids:
            try:
                out[mid] = self.get_match(mid, use_cache=use_cache)
            except Exception as e:
                out[mid] = {"_error": str(e)}
        return out

    # ---------- helper to clear cache items ----------
    def clear_cache_for(self, endpoint: str, params: Optional[Dict]=None):
        key = self._cache_key_for("GET", endpoint.lstrip("/"), params)
        # clear via module
        if _cache_module:
            try:
                _cache_module.save_json(key, None)  # some modules interpret None as delete
            except Exception:
                pass
        fn = os.path.join(self.cache_path, key + ".json")
        try:
            if os.path.exists(fn):
                os.remove(fn)
                return True
        except Exception:
            pass
        return False

