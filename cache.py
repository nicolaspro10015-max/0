# cache.py
import json
import os

try:
    import redis
except Exception:
    redis = None

REDIS_URL = os.environ.get("REDIS_URL", None)

def _connect_redis():
    if redis is None or REDIS_URL is None:
        return None
    try:
        return redis.from_url(REDIS_URL, socket_timeout=5)
    except Exception:
        return None

def save_json(key: str, obj, path: str = "data"):
    cli = _connect_redis()
    payload = json.dumps(obj, default=str)
    if cli:
        try:
            cli.set(key, payload, ex=24*3600)
            return True
        except Exception:
            try:
                import logging
                logging.getLogger("cache").warning("Redis save failed for key %s, falling back to file cache", key)
            except Exception:
                pass
            pass
    os.makedirs(path, exist_ok=True)
    tmp = os.path.join(path, f"{key}.json.tmp")
    final = os.path.join(path, f"{key}.json")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(payload)
    try:
        os.replace(tmp, final)
    except Exception:
        with open(final, "w", encoding="utf-8") as f:
            f.write(payload)
    return True

def load_json(key: str, path: str = "data"):
    cli = _connect_redis()
    if cli:
        try:
            v = cli.get(key)
            if v:
                if isinstance(v, bytes):
                    try:
                        v = v.decode("utf-8")
                    except Exception:
                        pass
                try:
                    return json.loads(v)
                except Exception:
                    return None
        except Exception:
            try:
                import logging
                logging.getLogger("cache").warning("Redis load failed for key %s, falling back to file cache", key)
            except Exception:
                pass
            pass
    p = os.path.join(path, f"{key}.json")
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    return None