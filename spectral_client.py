# spectral_client.py
# -*- coding: utf-8 -*-
"""
Lightweight Spectral client wrapper with endpoint support check and robust retries.
This file provides a minimal SpectralClient class used by historical_db.py.
"""
import time
import logging
from typing import Optional, Dict, Any
import requests

logger = logging.getLogger("spectral_client")
logger.addHandler(logging.NullHandler())


class SpectralClient:
    def __init__(self, base_url: str = "https://stats.spectral.gg/lrg2/api", timeout: float = 20.0, max_retries: int = 3):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.session = requests.Session()
        # Basic retry adapter
        try:
            from requests.adapters import HTTPAdapter
            from urllib3.util.retry import Retry
            retries = Retry(total=3, backoff_factor=1, status_forcelist=[429, 500, 502, 503, 504], raise_on_status=False)
            adapter = HTTPAdapter(max_retries=retries)
            self.session.mount("https://", adapter)
            self.session.mount("http://", adapter)
        except Exception:
            pass

    def _build_url(self, path: str) -> str:
        return f"{self.base_url}/{path.lstrip('/')}"

    def supports_endpoint(self, path: str) -> bool:
        """
        Lightweight check: avoid calling endpoints that are known to be unsupported.
        This method can be extended to cache results or probe HEAD endpoints.
        """
        # Quick heuristic: avoid '/summary' endpoints if base API doesn't support them
        if path.endswith("/summary"):
            return False
        return True

    def _request_with_retries(self, method: str, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        url = self._build_url(path)
        backoff = 1.0
        last_exc = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.request(method, url, params=params, timeout=self.timeout)
                if resp.status_code == 404:
                    logger.warning("Spectral returned 404 for %s — endpoint not found, aborting retries", url)
                    return {}
                if resp.status_code == 429:
                    ra = resp.headers.get("Retry-After")
                    try:
                        wait = float(ra) if ra is not None else backoff
                    except Exception:
                        wait = backoff
                    logger.warning("Spectral returned 429 for %s; sleeping %s seconds", url, wait)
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
                logger.warning("Spectral request failed (%s). Sleeping %ss (attempt %d/%d) for %s", e, backoff, attempt, self.max_retries, url)
                time.sleep(backoff + (0.1 * attempt))
                backoff *= 2
                continue
        raise last_exc

    def get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        return self._request_with_retries("GET", path, params=params)
