# -*- coding: utf-8 -*-
"""Tests du suivi de performance en production : profit (push=0, quart de
ligne), agregation (ROI, reussite, Brier, CLV, poussees), migration douce,
reglement des recos a la reception du resultat (1X2 + quart), commande /perf.
Hors-ligne, DB isolee par test."""
import logging
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.commands import Commands
from footbot.db import DB
from footbot.engine.perf import profit_units, summarize
from footbot.models import Match
from footbot.pipeline import Pipeline


class _Cfg(dict):
    def get(self, path, default=None):
        cur = self
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur


class _Router:
    def __init__(self, results):
        self.results = results
        self.adapters = []

    def result_all(self, m):
        return self.results.get(m.match_id, [])

    def result(self, m):
        return (self.results.get(m.match_id) or [(None, None)])[0]


class _BotStub:
    def __init__(self):
        self.sent = []

    def send(self, text, parse_mode=None):
        self.sent.append(text)
        return {"ok": True}

    def get_updates(self, offset=None, timeout=0):
        return []


def _match(mid="m:1", hours_delta=-3):
    ko = datetime.now(timezone.utc) + timedelta(hours=hours_delta)
    return Match(match_id=mid, source="fdata", kickoff_utc=ko, home="Arsenal",
                 away="Everton", home_norm="arsenal", away_norm="everton",
                 league="E0", league_label="Premier League", referee=None,
                 status="scheduled", alt_ids={})


def _insert_rec(db, match_id, market="1X2", line=None, outcome="HOME",
                odds=2.10, model_prob=0.60):
    payload = '{"outcome": "%s"}' % outcome
    db.exec(
        """INSERT OR REPLACE INTO recommendations
           (match_id, market_key, line, selection, odds, model_prob, edge, ev,
            confidence, stake_units, payload, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (match_id, market, line, "test", odds, model_prob, 0.10, 0.15, 0.7,
         1.0, payload, datetime.now(timezone.utc).isoformat()))


def _insert_match(db, mid, ko):
    db.exec(
        """INSERT OR REPLACE INTO matches
           (match_id, source, kickoff_utc, home, away, home_norm, away_norm,
            league, league_label, referee, status, alt_ids, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (mid, "fdata", ko.isoformat(), "Arsenal", "Everton", "arsenal",
         "everton", "E0", "Premier League", None, "scheduled", "{}",
         datetime.now(timezone.utc).isoformat()))


# ---------------- profit / agregation ----------------
def test_profit_units_win_loss_push_quarter():
    assert abs(profit_units(1.0, 2.10) - 1.10) < 1e-9
    assert abs(profit_units(0.0, 2.10) + 1.0) < 1e-9
    assert profit_units(0.5, 2.10) == 0.0              # push : mise rendue
    assert abs(profit_units(0.75, 2.0) - 0.5) < 1e-9   # demi-gain
    assert abs(profit_units(0.25, 2.0) + 0.5) < 1e-9   # demi-perte


def test_summarize_roi_hit_clv_by_market():
    rows = [
        {"market_key": "1X2", "hit": 1.0, "profit": 1.10, "model_prob": 0.60,
         "clv": 0.05, "sent": 1},
        {"market_key": "1X2", "hit": 0.0, "profit": -1.0, "model_prob": 0.40,
         "clv": None, "sent": 0},
        {"market_key": "TOTAL", "hit": 0.5, "profit": 0.0, "model_prob": 0.55,
         "clv": -0.02, "sent": 1},
    ]
    s = summarize(rows)
    assert s["all"]["n"] == 3
    assert abs(s["all"]["profit"] - 0.10) < 1e-9
    assert abs(s["all"]["roi"] - 0.10 / 3) < 1e-9
    assert abs(s["all"]["hit"] - 0.5) < 1e-9
    assert s["all"]["clv_n"] == 2
    assert abs(s["all"]["clv"] - 0.015) < 1e-9
    assert s["sent"]["n"] == 2
    assert abs(s["sent"]["profit"] - 1.10) < 1e-9
    assert set(s["by_market"]) == {"1X2", "TOTAL"}
    assert s["by_market"]["1X2"]["n"] == 2
    assert abs(s["by_market"]["1X2"]["roi"] - 0.05) < 1e-9
    assert s["by_market"]["TOTAL"]["hit"] == 0.5
    empty = summarize([])
    assert empty["all"]["n"] == 0 and empty["all"]["roi"] is None
    assert empty["sent"]["n"] == 0


# ---------------- DB : migration, reglement, drapeau sent ----------------
def test_db_migrate_settle_and_perf_rows(tmp_path):
    db = DB(str(tmp_path / "t.db"))
    _insert_rec(db, "m:1", "1X2", None, "HOME", 2.10, 0.60)
    _insert_rec(db, "m:1", "TOTAL", 2.25, "OVER", 1.90, 0.55)
    assert db.perf_rows() == []
    db.settle_recommendation("m:1", "1X2", 1.0, 1.10)
    db.settle_recommendation("m:1", "TOTAL", 0.25, -0.5)
    now = datetime.now(timezone.utc).isoformat()
    db.exec("INSERT OR REPLACE INTO sent_messages(match_id, market_key, message_id, sent_at) "
            "VALUES (?,?,?,?)", ("m:1", "1X2|UPD", "42", now))
    db.exec("INSERT OR REPLACE INTO sent_messages(match_id, market_key, message_id, sent_at) "
            "VALUES (?,?,?,?)", ("m:1", "TOTAL", "43", now))
    rows = db.perf_rows()
    assert len(rows) == 2
    by = {r["market_key"]: r for r in rows}
    assert by["1X2"]["sent"] == 1 and by["1X2"]["hit"] == 1.0
    assert abs(by["1X2"]["profit"] - 1.10) < 1e-9 and by["1X2"]["settled_at"]
    assert by["TOTAL"]["sent"] == 1 and by["TOTAL"]["hit"] == 0.25
    assert abs(by["TOTAL"]["profit"] + 0.5) < 1e-9
    # idempotent : un 2e reglement ecrase sans dupliquer
    db.settle_recommendation("m:1", "1X2", 0.0, -1.0)
    rows2 = db.perf_rows()
    assert len(rows2) == 2
    by2 = {r["market_key"]: r for r in rows2}
    assert by2["1X2"]["hit"] == 0.0 and abs(by2["1X2"]["profit"] + 1.0) < 1e-9


def test_legacy_db_migrates_perf_columns(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.executescript(
        """CREATE TABLE recommendations (
             match_id TEXT, market_key TEXT, line REAL, selection TEXT, odds REAL,
             model_prob REAL, edge REAL, ev REAL, confidence REAL, stake_units REAL,
             payload TEXT, created_at TEXT, PRIMARY KEY (match_id, market_key));
           CREATE TABLE sent_messages (
             match_id TEXT, market_key TEXT, message_id TEXT, sent_at TEXT,
             PRIMARY KEY (match_id, market_key));""")
    conn.execute("INSERT INTO recommendations VALUES ('m:0','1X2',NULL,'HOME',2.0,0.5,0.1,0.1,0.5,1.0,'{}','x')")
    conn.commit()
    conn.close()
    db = DB(path)
    cols = {r["name"] for r in db.query("PRAGMA table_info(recommendations)")}
    assert {"hit", "profit", "settled_at"} <= cols
    assert db.perf_rows() == []


# ---------------- pipeline : reglement au resultat ----------------
def test_results_update_settles_recos_and_quarter(tmp_path):
    db = DB(str(tmp_path / "r.db"))
    cfg = _Cfg({"timezone": "UTC", "agents": {"enabled": False},
                "calibration": {"alpha": 12.0, "min_n": 4}})
    _insert_match(db, "m:1", datetime.now(timezone.utc) - timedelta(hours=3))
    _insert_rec(db, "m:1", "1X2", None, "HOME", 2.10, 0.60)
    # TOTAL 2.25 OVER avec 2 buts : UNDER 2.0 push + OVER 2.5 perdu -> hit 0.25
    _insert_rec(db, "m:1", "TOTAL", 2.25, "OVER", 1.90, 0.55)
    # marche secondaire sans compteurs : non reglable, jamais invente
    _insert_rec(db, "m:1", "CORNERS", 9.5, "OVER", 1.90, 0.55)
    router = _Router({"m:1": [("fdata", {"home_goals": 1, "away_goals": 1})]})
    pipe = Pipeline(cfg, db, logging.getLogger("t"), router)
    stats = pipe.results_update(datetime.now(timezone.utc))
    assert stats["recorded"] == 1
    assert stats["settled"] == 2
    rows = {r["market_key"]: r for r in db.perf_rows()}
    assert set(rows) == {"1X2", "TOTAL"}
    assert rows["1X2"]["hit"] == 0.0
    assert abs(rows["1X2"]["profit"] + 1.0) < 1e-9
    assert abs(rows["TOTAL"]["hit"] - 0.25) < 1e-9
    assert abs(rows["TOTAL"]["profit"] - (0.25 * 0.90 - 0.75)) < 1e-9


# ---------------- commande /perf ----------------
def test_cmd_perf_format(tmp_path):
    db = DB(str(tmp_path / "c.db"))
    cmds = Commands(_Cfg({"timezone": "UTC"}), db, _BotStub(), logging.getLogger("t"))
    assert "aucune reco reglee" in cmds.cmd_perf()
    _insert_rec(db, "m:1", "1X2", None, "HOME", 2.10, 0.60)
    db.settle_recommendation("m:1", "1X2", 1.0, 1.10)
    txt = cmds.cmd_perf()
    assert "Poussees Telegram : n=0" in txt
    assert "ROI +110.0%" in txt
    assert "1X2 n=1 ROI +110.0%" in txt
    assert "pas un edge" in txt
