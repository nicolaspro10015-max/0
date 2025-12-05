# logger_config.py
# -*- coding: utf-8 -*-
from logging import getLogger, Logger, Formatter, StreamHandler
from logging.handlers import RotatingFileHandler
import logging
import json
import os
from typing import Optional

LOG_DIR = os.environ.get("LOG_DIR", "logs")
os.makedirs(LOG_DIR, exist_ok=True)
LOG_FILE = os.path.join(LOG_DIR, "opendota.log")

class JsonFormatter(Formatter):
    def format(self, record):
        payload = {
            "ts": int(record.created),
            "level": record.levelname,
            "name": record.name,
            "message": record.getMessage(),
            "module": record.module,
            "func": record.funcName,
            "line": record.lineno,
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)

def configure_logging(level: int = logging.INFO) -> Logger:
    root = getLogger()
    if root.handlers:
        return root  # already configured
    root.setLevel(level)
    # console
    ch = StreamHandler()
    ch.setLevel(level)
    ch.setFormatter(Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
    root.addHandler(ch)
    # rotating file with JSON formatter
    fh = RotatingFileHandler(LOG_FILE, maxBytes=10_000_000, backupCount=5, encoding="utf-8")
    fh.setLevel(level)
    fh.setFormatter(JsonFormatter())
    root.addHandler(fh)
    return root

# configure on import
configure_logging()