# -*- coding: utf-8 -*-
"""Construit l'archive livrable footbot_v1.1.0.zip (sans donnees, ni logs,
ni config.json contenant le token, ni caches)."""
import os
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "dist", "footbot_v1.1.0.zip")
INCLUDE_DIRS = ("footbot", "tests", "tools", ".github")
INCLUDE_FILES = ("main.py", "requirements.txt", "config.example.json",
                 "start_bot.bat", "GUIDE.md", "README.md", ".gitignore")
EXCLUDE_PARTS = ("__pycache__", "dist", "data", "logs", "data_test", "venv")
EXCLUDE_FILES = ("probe_history.py", "probe_csv_debug.py", "config.json")

os.makedirs(os.path.dirname(OUT), exist_ok=True)
if os.path.exists(OUT):
    os.remove(OUT)

def wanted(rel):
    parts = rel.replace("\\", "/").split("/")
    if any(p in EXCLUDE_PARTS for p in parts[:-1]):
        return False
    if parts[-1] in EXCLUDE_FILES or parts[-1].endswith(".pyc"):
        return False
    return True

n = 0
with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
    for d in INCLUDE_DIRS:
        base = os.path.join(ROOT, d)
        for dirpath, _dirs, files in os.walk(base):
            for fn in files:
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, ROOT)
                if wanted(rel):
                    z.write(full, os.path.join("footbot", rel))
                    n += 1
    for fn in INCLUDE_FILES:
        full = os.path.join(ROOT, fn)
        if os.path.exists(full):
            z.write(full, os.path.join("footbot", fn))
            n += 1
print(f"{OUT} : {n} fichiers, {os.path.getsize(OUT)} octets")
