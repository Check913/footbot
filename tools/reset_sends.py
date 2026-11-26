# -*- coding: utf-8 -*-
"""Reinitialise les envois (sent_messages + recommendations) apres une periode
de dry-run, pour que la premiere boucle reelle pousse les recommandations
en attente. La base (historique, cotes, cache HTTP) est preservee."""
import os
import sqlite3
import sys

path = sys.argv[1] if len(sys.argv) > 1 else os.path.join("data", "footbot.sqlite3")
c = sqlite3.connect(path)
n1 = c.execute("DELETE FROM sent_messages").rowcount
n2 = c.execute("DELETE FROM recommendations").rowcount
c.commit()
c.close()
print(f"sent_messages effaces : {n1} | recommendations effacees : {n2}")
