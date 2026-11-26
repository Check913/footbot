# -*- coding: utf-8 -*-
"""Rapport rapide de la base FootBot (outillage de diagnostic)."""
import json
import sqlite3
import sys

path = sys.argv[1] if len(sys.argv) > 1 else "data/footbot.sqlite3"
c = sqlite3.connect(path)
c.row_factory = sqlite3.Row
out = {}
for t in ("matches", "team_stats", "referee_stats", "quotes", "evidence",
          "sent_messages", "outcomes"):
    try:
        out[t] = c.execute(f"SELECT COUNT(*) AS n FROM {t}").fetchone()["n"]
    except Exception as e:
        out[t] = f"ERR {e}"
try:
    out["health"] = [dict(r) for r in c.execute(
        "SELECT * FROM source_health ORDER BY rowid DESC LIMIT 15")]
except Exception as e:
    out["health"] = f"ERR {e}"
try:
    out["kv_cache_keys"] = [r["k"] for r in c.execute(
        "SELECT key AS k FROM kv ORDER BY rowid DESC LIMIT 12")]
except Exception as e:
    out["kv_cache_keys"] = f"ERR {e}"
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
