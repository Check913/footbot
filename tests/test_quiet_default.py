# -*- coding: utf-8 -*-
"""Mode actif par defaut : push des recommandations + digest quotidien,
desactivables via config (retour possible en mode veille)."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.config import Config
from footbot.db import DB
from footbot.models import Recommendation
from footbot.telegram import TelegramBot
from footbot.agents.valuehunt import ValueHunt


def _cfg(tmp_path, monkeypatch, enabled=None):
    monkeypatch.chdir(tmp_path)          # aucun config.json local
    cfg = Config(str(tmp_path / "absent.json"))
    if enabled is not None:
        cfg._d["schedule"]["push_recommendations"] = bool(enabled)
        cfg._d["value"]["digest_enabled"] = bool(enabled)
    return cfg


class _Log:
    def info(self, *a, **k): pass
    def warning(self, *a, **k): pass
    def error(self, *a, **k): pass
    def debug(self, *a, **k): pass
    def exception(self, *a, **k): pass


def _seed(db, now):
    ko = now + timedelta(hours=3)
    db.exec(
        "INSERT OR REPLACE INTO matches (match_id, source, kickoff_utc, home, away, "
        "home_norm, away_norm, league, league_label, status) VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("t:1", "t", ko.isoformat(), "Alpha", "Beta", "alpha", "beta", "E0",
         "Premier League (ANG)", "scheduled"))
    db.save_recommendation(Recommendation(
        match_id="t:1", match_label="Alpha - Beta", kickoff_utc=ko,
        league_label="Premier League (ANG)", market_key="1X2",
        selection="HOME", line=None, odds=2.10, model_prob=0.55, edge=0.05,
        ev=0.12, confidence=0.6, stake_units=0.5, bookmaker="B365",
        outcome="HOME"))
    return ko


def test_defaults_are_active(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monkeypatch)
    assert cfg.get("schedule.push_recommendations") is True
    assert cfg.get("value.digest_enabled") is True


def test_push_sends_by_default(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monkeypatch)
    db = DB(str(tmp_path / "db.sqlite3"))
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _seed(db, now)
    bot = TelegramBot(cfg, db, _Log())
    called = []
    bot.send = lambda *a, **k: called.append(1) or 42
    assert bot.push_pending(now=now) == 1
    assert len(called) == 1


def test_push_can_be_disabled(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monkeypatch, enabled=False)
    db = DB(str(tmp_path / "db.sqlite3"))
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _seed(db, now)
    bot = TelegramBot(cfg, db, _Log())
    called = []
    bot.send = lambda *a, **k: called.append(1) or 42
    assert bot.push_pending(now=now) == 0
    assert called == []


def test_value_digest_sends_by_default(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monkeypatch)
    db = DB(str(tmp_path / "db.sqlite3"))
    vh = ValueHunt(cfg, db, _Log())
    sent = []

    class _Bot:
        def send(self, *a, **k):
            sent.append(1)
            return 42

    now = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    assert vh.maybe_digest(_Bot(), now=now) is True
    assert len(sent) == 1
    # anti-doublon : un seul digest par jour
    assert vh.maybe_digest(_Bot(), now=now) is False
    assert len(sent) == 1


def test_value_digest_can_be_disabled(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monkeypatch, enabled=False)
    db = DB(str(tmp_path / "db.sqlite3"))
    vh = ValueHunt(cfg, db, _Log())

    class _Bot:
        def send(self, *a, **k):
            raise AssertionError("aucun digest ne doit partir quand c'est desactive")

    now = datetime.now(timezone.utc).replace(hour=12, minute=0)
    assert vh.maybe_digest(_Bot(), now=now) is False
