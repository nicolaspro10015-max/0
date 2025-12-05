# health_check.py
# simple health endpoint using Flask (optional)
from flask import Flask, jsonify
import sqlite3
import os
import logging
try:
    import redis
except Exception:
    redis = None

app = Flask(__name__)
logger = logging.getLogger("health_check")

DB_PATH = os.environ.get("DB_PATH", "dota_hist.db")
REDIS_URL = os.environ.get("REDIS_URL")

@app.route("/health")
def health():
    status = {"db": False, "redis": None}
    # DB check
    try:
        conn = sqlite3.connect(DB_PATH, timeout=5)
        cur = conn.cursor()
        cur.execute("SELECT 1")
        conn.close()
        status["db"] = True
    except Exception as e:
        logger.exception("DB health check failed: %s", e)
        status["db"] = False
    # Redis check
    if redis and REDIS_URL:
        try:
            cli = redis.from_url(REDIS_URL)
            cli.ping()
            status["redis"] = True
        except Exception as e:
            logger.exception("Redis health check failed: %s", e)
            status["redis"] = False
    else:
        status["redis"] = None
    return jsonify(status)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("HEALTH_PORT", 8080)))