# -*- coding: utf-8 -*-
"""Bouton de correction : parse du score, override manuel en DB, flux Telegram
(callback + reponse « 2-1 » / annuler / chat non autorise / expiration),
commande /corriger, et priorite de l'override dans results_update.
Aucun reseau : tout est teste hors-ligne (DB isolee par test via tmp_path)."""
import logging
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.commands import Commands, parse_score
from footbot.db import DB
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


class _Bot:
    def __init__(self):
        self.sent = []
        self.answers = []

    def send(self, text, parse_mode="default", buttons=None):
        self.sent.append(text)
        return 1

    def answer_callback(self, callback_id, text=None, show_alert=False):
        self.answers.append(text)
        return {}


def _cmds(db, bot, chat_id=42):
    cfg = _Cfg({"telegram": {"chat_id": chat_id}, "timezone": "UTC"})
    return Commands(cfg, db, bot, logging.getLogger("t"))


def _match(mid="m1", home="Arsenal", away="Everton", hours_delta=None):
    ko = None
    if hours_delta is not None:
        ko = datetime.now(timezone.utc) + timedelta(hours=hours_delta)
    return Match(match_id=mid, source="espn", kickoff_utc=ko, home=home, away=away,
                 home_norm=home.lower(), away_norm=away.lower(), league="eng.1",
                 league_label="Premier League", referee=None, status="scheduled",
                 alt_ids={})


def _msg(text, chat_id=42):
    return {"message": {"text": text, "chat": {"id": chat_id}}}


# ---------------- parse du score ----------------
def test_parse_score_variants():
    assert parse_score("2-1") == (2.0, 1.0)
    assert parse_score("2:1") == (2.0, 1.0)
    assert parse_score(" 2 - 1 ") == (2.0, 1.0)
    assert parse_score("0-0") == (0.0, 0.0)
    assert parse_score("2x1") is None
    assert parse_score("abc") is None
    assert parse_score("") is None
    assert parse_score("2-1-3") is None


# ---------------- DB : overrides ----------------
def test_db_override_roundtrip_and_upsert(tmp_path):
    db = DB(str(tmp_path / "t.sqlite3"))
    assert db.get_result_override("nope") is None
    db.set_result_override("m1", 2, 1, note="tg:42")
    ov = db.get_result_override("m1")
    assert ov["home_goals"] == 2.0 and ov["away_goals"] == 1.0
    # une 2e correction remplace la 1re
    db.set_result_override("m1", 3, 3, note="tg:42")
    ov = db.get_result_override("m1")
    assert ov["home_goals"] == 3.0 and ov["away_goals"] == 3.0


# ---------------- flux bouton Telegram ----------------
def test_callback_button_arms_pending(tmp_path):
    db = DB(str(tmp_path / "t.sqlite3"))
    bot = _Bot()
    cmds = _cmds(db, bot)
    db.upsert_match(_match())
    upd = {"callback_query": {"id": "c1", "data": "corr:m1",
                              "message": {"chat": {"id": 42}}}}
    assert cmds.handle(upd) is True
    assert bot.answers and "2-1" in bot.answers[0]
    st = db.kv_get("corr_pending") or {}
    assert st.get("match_id") == "m1" and str(st.get("chat_id")) == "42"


def test_pending_score_applies_override(tmp_path):
    db = DB(str(tmp_path / "t.sqlite3"))
    bot = _Bot()
    cmds = _cmds(db, bot)
    db.upsert_match(_match())
    cmds.handle({"callback_query": {"id": "c2", "data": "corr:m1",
                                    "message": {"chat": {"id": 42}}}})
    assert cmds.handle(_msg("2-1")) is True
    ov = db.get_result_override("m1")
    assert ov["home_goals"] == 2.0 and ov["away_goals"] == 1.0
    assert db.kv_get("corr_pending") is None
    assert any("corrig" in s.lower() for s in bot.sent)


def test_pending_invalid_score_keeps_waiting(tmp_path):
    db = DB(str(tmp_path / "t.sqlite3"))
    bot = _Bot()
    cmds = _cmds(db, bot)
    db.upsert_match(_match())
    cmds.handle({"callback_query": {"id": "c3", "data": "corr:m1",
                                    "message": {"chat": {"id": 42}}}})
    assert cmds.handle(_msg("2x1")) is True
    assert db.kv_get("corr_pending") is not None          # toujours arme
    assert any("invalide" in s.lower() for s in bot.sent)


def test_pending_cancel_clears_state(tmp_path):
    db = DB(str(tmp_path / "t.sqlite3"))
    bot = _Bot()
    cmds = _cmds(db, bot)
    cmds.handle({"callback_query": {"id": "c4", "data": "corr:m1",
                                    "message": {"chat": {"id": 42}}}})
    assert cmds.handle(_msg("annuler")) is True
    assert db.kv_get("corr_pending") is None
    assert db.get_result_override("m1") is None


def test_pending_from_other_chat_ignored(tmp_path):
    db = DB(str(tmp_path / "t.sqlite3"))
    bot = _Bot()
    cmds = _cmds(db, bot)
    cmds.handle({"callback_query": {"id": "c5", "data": "corr:m1",
                                    "message": {"chat": {"id": 42}}}})
    # chat non autorise : aucune correction
    assert cmds.handle(_msg("2-1", chat_id=99)) is False
    assert db.get_result_override("m1") is None
    # bouton clique depuis un autre chat : refuse, l'etat arme ne bouge pas
    bot2 = _Bot()
    cmds2 = _cmds(db, bot2)
    cmds2.handle({"callback_query": {"id": "c6", "data": "corr:m1",
                                     "message": {"chat": {"id": 99}}}})
    assert bot2.answers == ["Bouton indisponible."]
    st = db.kv_get("corr_pending") or {}
    assert st.get("match_id") == "m1"


def test_stale_pending_expires(tmp_path):
    db = DB(str(tmp_path / "t.sqlite3"))
    bot = _Bot()
    cmds = _cmds(db, bot)
    old = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    db.kv_set("corr_pending", {"chat_id": 42, "match_id": "m1", "at": old})
    assert cmds.handle(_msg("2-1")) is False              # expire -> ignore
    assert db.kv_get("corr_pending") is None              # nettoye


# ---------------- commande /corriger ----------------
def test_cmd_corriger_by_team_name(tmp_path):
    db = DB(str(tmp_path / "t.sqlite3"))
    bot = _Bot()
    cmds = _cmds(db, bot)
    db.upsert_match(_match(mid="cmd:1", home="Lyon", away="Marseille",
                           hours_delta=1))
    reply = cmds.cmd_corriger("Lyon 3-2")
    assert "corrig" in reply.lower()
    ov = db.get_result_override("cmd:1")
    assert ov["home_goals"] == 3.0 and ov["away_goals"] == 2.0
    assert cmds.cmd_corriger("3-2").startswith("Usage")   # equipe vide -> usage
    assert "Aucun match" in cmds.cmd_corriger("Inconnu FC 1-0")


def test_dispatch_routes_corriger(tmp_path):
    db = DB(str(tmp_path / "t.sqlite3"))
    bot = _Bot()
    cmds = _cmds(db, bot)
    db.upsert_match(_match(mid="cmd:2", hours_delta=1))
    assert cmds.handle(_msg("/corriger arsenal 1-1")) is True
    ov = db.get_result_override("cmd:2")
    assert ov and ov["home_goals"] == 1.0 and ov["away_goals"] == 1.0


# ---------------- priorite de l'override dans le pipeline ----------------
class _RouterNoSources:
    """Aucune source dispo : sans override, aucun resultat ne serait enregistre."""

    def result_all(self, m):
        return []

    def result(self, m):
        return None, None


def _insert_rec(db, match_id, outcome="HOME"):
    db.exec(
        """INSERT OR REPLACE INTO recommendations
           (match_id, market_key, line, selection, odds, model_prob, edge, ev,
            confidence, stake_units, payload, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (match_id, "1X2", None, "Victoire domicile", 2.10, 0.60, 0.10, 0.15,
         0.7, 1.0, f'{{"outcome": "{outcome}"}}',
         datetime.now(timezone.utc).isoformat()))


def test_pipeline_results_update_prefers_manual_override(tmp_path):
    db = DB(str(tmp_path / "t.sqlite3"))
    cfg = _Cfg({"timezone": "UTC", "calibration": {"alpha": 12.0, "min_n": 4}})
    db.upsert_match(_match(mid="ov:1", hours_delta=-3))
    db.set_result_override("ov:1", 4, 0, note="tg:42")
    _insert_rec(db, "ov:1")
    pipe = Pipeline(cfg, db, logging.getLogger("t"), _RouterNoSources())
    stats = pipe.results_update(datetime.now(timezone.utc))
    assert stats["recorded"] >= 1
    row = db.query("SELECT home_goals, away_goals FROM outcomes WHERE match_id=?",
                   ("ov:1",))[0]
    assert row["home_goals"] == 4.0 and row["away_goals"] == 0.0
    assert db.query("SELECT status FROM matches WHERE match_id=?",
                    ("ov:1",))[0]["status"] == "finished"
    assert stats["calibrated"] >= 1


def test_pipeline_results_update_without_override_uses_router(tmp_path):
    db = DB(str(tmp_path / "t.sqlite3"))
    cfg = _Cfg({"timezone": "UTC", "calibration": {"alpha": 12.0, "min_n": 4}})
    db.upsert_match(_match(mid="auto:1", hours_delta=-3))

    class _Router:
        def result_all(self, m):
            return [("espn", {"home_goals": 1, "away_goals": 1})]

        def result(self, m):
            return None, None

    _insert_rec(db, "auto:1", outcome="DRAW")
    pipe = Pipeline(cfg, db, logging.getLogger("t"), _Router())
    stats = pipe.results_update(datetime.now(timezone.utc))
    assert stats["recorded"] >= 1
    row = db.query("SELECT home_goals, away_goals FROM outcomes WHERE match_id=?",
                   ("auto:1",))[0]
    assert row["home_goals"] == 1.0 and row["away_goals"] == 1.0
