"""Load .env into os.environ before other modules read configuration.

Import this first (app.py and tests do). Works locally and on Railway
(Railway injects real env vars; existing vars are never overwritten).
"""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def load(path=None):
    path = path or os.path.join(BASE_DIR, ".env")
    if not os.path.exists(path):
        return
    for raw in open(path, encoding="utf-8", errors="ignore"):
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and not os.environ.get(k):
            os.environ[k] = v


load()
