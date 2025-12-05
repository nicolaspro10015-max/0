# multi_api_client.py
# -*- coding: utf-8 -*-
import time
import threading
import logging
import concurrent.futures
from typing import Optional, Dict, Any

logger = logging.getLogger("multi_api_client")


class CircuitState:
    """Простой circuit breaker для API клиента."""
    def __init__(self, fail_threshold: int = 5, cooldown_seconds: int = 60):
        self.fail_threshold = fail_threshold
        self.cooldown_seconds = cooldown_seconds
        self.fail_count = 0
        self.open_until = 0.0
        self.lock = threading.Lock()

    def record_success(self):
        with self.lock:
            self.fail_count = 0
            self.open_until = 0.0

    def record_failure(self):
        with self.lock:
            self.fail_count += 1
            if self.fail_count >= self.fail_threshold:
                self.open_until = time.time() + self.cooldown_seconds
                logger.warning("Circuit opened for %s seconds", self.cooldown_seconds)

    def is_open(self) -> bool:
        with self.lock:
            if self.open_until and time.time() < self.open_until:
                return True
            if self.open_until and time.time() >= self.open_until:
                self.fail_count = 0
                self.open_until = 0.0
                return False
            return False


class MultiAPIClient:
    """
    Обёртка для двух API клиентов: primary и secondary.
    По умолчанию: последовательный режим (primary -> secondary -> cache).
    Опция parallel_first: отправляет запрос параллельно к обоим и возвращает первый успешный ответ.
    Атрибут last_source содержит "primary", "secondary" или "cache" после успешного запроса.
    """
    def __init__(self,
                 primary_client,
                 secondary_client,
                 *,
                 retry_attempts: int = 2,
                 backoff_factor: float = 0.5,
                 primary_circuit: CircuitState = None,
                 secondary_circuit: CircuitState = None,
                 parallel_first: bool = False):
        self.primary = primary_client
        self.secondary = secondary_client
        self.retry_attempts = int(retry_attempts)
        self.backoff_factor = float(backoff_factor)
        self.primary_state = primary_circuit or CircuitState()
        self.secondary_state = secondary_circuit or CircuitState()
        self._lock = threading.Lock()
        self.metrics = {"primary_fail": 0, "secondary_fail": 0, "primary_success": 0, "secondary_success": 0}
        self.last_source: Optional[str] = None
        self.parallel_first = bool(parallel_first)

    def _attempt(self, client, state: CircuitState, method: str, *args, **kwargs):
        if state.is_open():
            raise RuntimeError("circuit_open")
        last_exc = None
        for attempt in range(1, self.retry_attempts + 1):
            try:
                fn = getattr(client, method)
                res = fn(*args, **kwargs)
                state.record_success()
                return res
            except Exception as e:
                last_exc = e
                state.record_failure()
                sleep = self.backoff_factor * (2 ** (attempt - 1))
                logger.debug("Attempt %d failed for %s: %s; sleeping %.2fs", attempt, method, e, sleep)
                time.sleep(sleep)
        raise last_exc

    def _attempt_wrapper(self, client, state, method, *args, **kwargs):
        """Helper for parallel execution: returns result or raises."""
        return self._attempt(client, state, method, *args, **kwargs)

    def get(self, endpoint: str, params: Optional[Dict] = None, use_cache: Optional[bool] = None) -> Any:
        # Parallel-first mode: fire both and return first successful
        if self.parallel_first:
            logger.debug("Parallel-first mode enabled for %s", endpoint)
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                futures = {}
                if not self.primary_state.is_open():
                    futures[ex.submit(self._attempt_wrapper, self.primary, self.primary_state, "get", endpoint, params, use_cache)] = "primary"
                if not self.secondary_state.is_open():
                    futures[ex.submit(self._attempt_wrapper, self.secondary, self.secondary_state, "get", endpoint, params, use_cache)] = "secondary"
                if not futures:
                    logger.info("Both circuits open in parallel mode for %s", endpoint)
                for fut in concurrent.futures.as_completed(futures):
                    src = futures[fut]
                    try:
                        res = fut.result()
                        with self._lock:
                            if src == "primary":
                                self.metrics["primary_success"] += 1
                            else:
                                self.metrics["secondary_success"] += 1
                        self.last_source = src
                        logger.info("Got response from %s for %s", src, endpoint)
                        return res
                    except Exception as e:
                        logger.debug("%s failed in parallel mode for %s: %s", src, endpoint, e)
                        with self._lock:
                            if src == "primary":
                                self.metrics["primary_fail"] += 1
                            else:
                                self.metrics["secondary_fail"] += 1
            # if parallel attempts failed, fall through to sequential fallback/cache below

        # Sequential: try primary then secondary
        if not self.primary_state.is_open():
            try:
                res = self._attempt(self.primary, self.primary_state, "get", endpoint, params, use_cache)
                with self._lock:
                    self.metrics["primary_success"] += 1
                self.last_source = "primary"
                logger.debug("Response from primary for %s", endpoint)
                return res
            except Exception as e:
                logger.warning("Primary failed for %s: %s", endpoint, e)
                with self._lock:
                    self.metrics["primary_fail"] += 1
        else:
            logger.info("Primary circuit open, skipping primary for %s", endpoint)

        if not self.secondary_state.is_open():
            try:
                res = self._attempt(self.secondary, self.secondary_state, "get", endpoint, params, use_cache)
                with self._lock:
                    self.metrics["secondary_success"] += 1
                self.last_source = "secondary"
                logger.debug("Response from secondary for %s", endpoint)
                return res
            except Exception as e:
                logger.warning("Secondary failed for %s: %s", endpoint, e)
                with self._lock:
                    self.metrics["secondary_fail"] += 1
        else:
            logger.info("Secondary circuit open, skipping secondary for %s", endpoint)

        # Fallback: try cache on primary if available
        try:
            if hasattr(self.primary, "_load_from_cache") and hasattr(self.primary, "_cache_key_for"):
                cache_key = self.primary._cache_key_for("GET", endpoint, params)
                cached = self.primary._load_from_cache(cache_key)
                if cached is not None:
                    self.last_source = "cache"
                    logger.warning("Returning stale cache for %s", endpoint)
                    return cached
        except Exception:
            logger.exception("Cache fallback failed for %s", endpoint)

        raise RuntimeError(f"Both APIs failed for endpoint {endpoint}")

    def get_match(self, match_id: int, use_cache: Optional[bool] = None):
        return self.get(f"matches/{int(match_id)}", params=None, use_cache=use_cache)

    def get_team_matches(self, team_id: int, params: Optional[Dict] = None, use_cache: Optional[bool] = None):
        return self.get(f"teams/{int(team_id)}/matches", params=params or {"limit": 1000}, use_cache=use_cache)

    def metrics_snapshot(self) -> Dict[str, int]:
        with self._lock:
            return dict(self.metrics)
