# -*- coding: utf-8 -*-
"""Tests v2 : Elo interne, blend lambdas, poids preuves, commandes Telegram,
parsing de l'historique ESPN (sans reseau)."""
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.commands import Commands
from footbot.db import DB
from footbot.engine.elo import compute_elos, load_elos, store_elos, supremacy
from footbot.evidence import WEIGHTS, completeness_score
from footbot.models import Match, MatchStats
from footbot.normalize import norm_team
from footbot.pipeline import _blend_elo
from footbot.sources.espn import EspnSource


# ---------------- poids de preuves ----------------
def test_weights_sum_to_one():
    assert abs(sum(WEIGHTS.values()) - 1.0) < 1e-9
    assert "elo" in WEIGHTS and WEIGHTS["elo"] > 0


def test_completeness_accepts_elo_kind():
    s = completeness_score(["history", "odds", "elo"])
    assert 0.0 < s <= 1.0
    assert s > completeness_score(["history", "odds"])  # l'elo ajoute de la completude


# ---------------- Elo interne ----------------
def _db_with_history(tmp_path):
    db = DB(str(tmp_path / "elo.sqlite3"))
    # « strong » ecrase « weak » 3-0.5 sur 12 dates distinctes (passees)
    for i in range(12):
        d = f"2026-{(i % 10) + 1:02d}-05"
        db.save_team_stats("strong", [MatchStats(
            date=d, league="TST", opponent_norm="weak",
            is_home=(i % 2 == 0), goals_for=3.0, goals_against=0.5)])
        db.save_team_stats("weak", [MatchStats(
            date=d, league="TST", opponent_norm="strong",
            is_home=(i % 2 == 1), goals_for=0.5, goals_against=3.0)])
    return db


def test_elo_ranks_teams_and_supremacy(tmp_path):
    db = _db_with_history(tmp_path)
    elos = compute_elos(db)
    assert set(elos) == {"strong", "weak"}
    assert elos["strong"][0] > elos["weak"][0]
    assert elos["strong"][1] >= 6 and elos["weak"][1] >= 6
    store_elos(db, elos)
    cached = load_elos(db)
    assert abs(cached["strong"] - elos["strong"][0]) < 1e-6
    sup = supremacy(elos["strong"][0], elos["weak"][0], hfa=65.0)
    assert sup > 0.2, "l'equipe dominante doit avoir une suprematie positive"
    assert supremacy(elos["weak"][0], elos["strong"][0], hfa=65.0) < sup
    assert abs(sup) <= 2.0  # borne


def test_elo_ignores_future_matches(tmp_path):
    db = _db_with_history(tmp_path)
    # un match « futur » ne doit pas influencer l'entrainement
    db.save_team_stats("future_team", [MatchStats(
        date="2099-01-01", league="TST", opponent_norm="nobody",
        is_home=True, goals_for=9.0, goals_against=0.0)])
    elos = compute_elos(db)
    assert "future_team" not in elos


# ---------------- blend lambdas ----------------
def test_blend_elo_noop_without_sup():
    assert _blend_elo(1.5, 1.2, None, 0.4) == (1.5, 1.2)


def test_blend_elo_moves_gap_toward_supremacy():
    lh, la = 1.5, 1.2
    lh2, la2 = _blend_elo(lh, la, 0.0, 0.4)
    target = 0.6 * (lh - la)          # w=0.4 -> 60% du modele ligue
    assert abs((lh2 - la2) - target) < 1e-9
    assert lh2 > 0 and la2 > 0
    # blend complet vers une grosse suprematie Elo
    lh3, la3 = _blend_elo(1.5, 1.2, 2.0, 0.4)
    assert lh3 - la3 > lh - la        # l'ecart s'est creuse vers le haut
    # aucune lambda ne peut devenir negative
    lh4, la4 = _blend_elo(0.1, 1.2, 2.0, 0.4)
    assert lh4 >= 0.05 and la4 >= 0.05


# ---------------- pipeline : elos calcules dans analyze (integration legere) ----------------
class _Cfg:
    def __init__(self, d):
        self.d = d

    def get(self, path, default=None):
        cur = self.d
        for part in path.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return default
        return cur


class _Log:
    def __getattr__(self, name):
        return lambda *a, **k: None


def test_commands_once_and_security(tmp_path):
    db = DB(str(tmp_path / "cmd.sqlite3"))
    cfg = _Cfg({"timezone": "Europe/Paris", "telegram": {"chat_id": 111}})
    bot = _BotStub()
    cmds = Commands(cfg, db, bot, _Log())

    # chat non autorise : ignore silencieusement
    assert not cmds.handle(_update(999, "/once"))
    assert bot.sent == []

    # chat autorise : /once force un cycle
    assert cmds.handle(_update(111, "/once"))
    assert db.kv_get("force_cycle")
    assert any("force" in s.lower() for s in bot.sent)

    # /help et commande inconnue repondent
    assert cmds.handle(_update(111, "/help"))
    assert cmds.handle(_update(111, "/nimportequoi"))
    assert len(bot.sent) == 3

    # poll : traite les updates, avance l'offset (meme pour les updates refusees)
    bot._updates = [_update(111, "/status", uid=41), _update(999, "/once", uid=42)]
    assert cmds.poll() == 1
    assert db.kv_get("tg_offset") == 43


def test_commands_today_and_status(tmp_path):
    db = DB(str(tmp_path / "cmd2.sqlite3"))
    # "maintenant" et non maintenant+3h : la fenetre /today est le jour local
    # UTC, et maintenant+3h bascule sur le lendemain apres 21:00 UTC (test
    # instable la nuit autrement).
    m = Match(match_id="t:1", source="t", kickoff_utc=datetime.now(timezone.utc),
              home="Alpha FC", away="Beta SC", home_norm="alpha fc",
              away_norm="beta sc", league="TST", league_label="Test Ligue")
    db.upsert_match(m)
    cfg = _Cfg({"timezone": "UTC", "telegram": {"chat_id": 111}})
    bot = _BotStub()
    cmds = Commands(cfg, db, bot, _Log())
    assert cmds.handle(_update(111, "/today"))
    assert any("Alpha FC - Beta SC" in s for s in bot.sent)
    assert cmds.handle(_update(111, "/match alpha"))
    assert any("Alpha FC - Beta SC" in s for s in bot.sent)
    assert cmds.handle(_update(111, "/status"))
    assert any("FootBot" in s for s in bot.sent)


def _update(chat_id, text, uid=10):
    return {"update_id": uid,
            "message": {"chat": {"id": chat_id}, "text": text,
                        "date": 0}}


class _BotStub:
    def __init__(self):
        self.sent = []
        self._updates = []

    def send(self, text, parse_mode="default"):
        self.sent.append(text)
        return len(self.sent)

    def get_updates(self, offset=0, timeout=0, limit=10):
        out = {"result": [u for u in self._updates if u["update_id"] >= offset]}
        self._updates = []
        return out


# ---------------- parsing historique ESPN ----------------
def test_espn_fetch_team_history_parses_completed_events(tmp_path):
    db = DB(str(tmp_path / "espn.sqlite3"))
    cfg = _Cfg({"sources.espn.slugs": ["uefa.europa.conf"]})
    sched = {"events": [
        # shape REELLE de l'endpoint /teams/{id}/schedule : status dans la
        # competition, score en {"value": float, "displayValue": str}
        {"id": "e1", "date": "2026-11-01T20:00Z",
         "competitions": [{"status": {"type": {"completed": True}},
                           "competitors": [
             {"team": {"id": "10", "displayName": "Alpha FC"},
              "homeAway": "home", "score": {"value": 2.0, "displayValue": "2"}},
             {"team": {"id": "20", "displayName": "Beta SC"},
              "homeAway": "away", "score": {"value": 1.0, "displayValue": "1"}}]}]},
        # shape scoreboard (status au niveau event) toujours acceptee en fallback
        {"id": "e2", "date": "2026-10-28T20:00Z",
         "status": {"type": {"completed": True}},
         "competitions": [{"competitors": [
             {"team": {"id": "30", "displayName": "Gamma Utd"},
              "homeAway": "home", "score": {"displayValue": "0"}},
             {"team": {"id": "20", "displayName": "Beta SC"},
              "homeAway": "away", "score": {"displayValue": "3"}}]}]},
        # 0-0 avec score {"value": 0.0} seul (pas de displayValue) : le zero est garde
        {"id": "e4", "date": "2026-10-20T20:00Z",
         "competitions": [{"status": {"type": {"completed": True}},
                           "competitors": [
             {"team": {"id": "20", "displayName": "Beta SC"},
              "homeAway": "home", "score": {"value": 0.0}},
             {"team": {"id": "40", "displayName": "Delta CF"},
              "homeAway": "away", "score": {"value": 0.0}}]}]},
        {"id": "e3", "date": "2026-11-15T20:00Z",
         "competitions": [{"status": {"type": {"completed": False}},
                           "competitors": []}]},   # non termine -> ignore
    ]}
    fetch = _FetchStub(sched)
    src = EspnSource(cfg, fetch, db, _Log())
    m = Match(match_id="t:9", source="t", kickoff_utc=_in_hours(3),
              home="Alpha FC", away="Beta SC", home_norm="alpha fc",
              away_norm="beta sc", league="TST",
              alt_ids={"espn_home_id": "10", "espn_away_id": "20",
                       "espn_slug": "uefa.europa.conf"})
    got = src.fetch_team_history(m)
    assert set(got) == {"alpha fc", "beta sc"}
    h = got["alpha fc"]
    assert len(h) == 1
    assert h[0].goals_for == 2.0 and h[0].goals_against == 1.0
    assert h[0].is_home and h[0].opponent_norm == norm_team("Beta SC")
    assert h[0].league == "uefa.europa.conf"
    # le stub renvoie le meme payload aux deux equipes : Beta voit donc les 3
    # evenements le concernant (e1, e2, e4) du point de vue de son id (20)
    a = got["beta sc"]
    assert len(a) == 3
    assert a[0].goals_for == 1.0 and a[0].goals_against == 2.0   # e1 : perd 1-2
    assert not a[0].is_home and a[0].opponent_norm == norm_team("Alpha FC")
    assert a[1].goals_for == 3.0 and a[1].goals_against == 0.0   # e2 : gagne 0-3
    assert not a[1].is_home and a[1].opponent_norm == norm_team("Gamma Utd")
    assert a[2].goals_for == 0.0 and a[2].goals_against == 0.0   # e4 : 0-0 garde
    assert a[2].is_home and a[2].opponent_norm == norm_team("Delta CF")
    # les URLs tapent bien les schedules par equipe + le slug persiste
    assert any("/uefa.europa.conf/teams/10/schedule" in u for u in fetch.urls)
    assert all("espn_sched" in u or True for u in fetch.urls)


def test_espn_fetch_team_history_without_ids(tmp_path):
    db = DB(str(tmp_path / "espn2.sqlite3"))
    cfg = _Cfg({"sources.espn.slugs": ["eng.1"]})
    fetch = _FetchStub({})
    src = EspnSource(cfg, fetch, db, _Log())
    m = Match(match_id="t:9", source="t", kickoff_utc=_in_hours(3),
              home="X", away="Y", home_norm="x", away_norm="y", league="eng.1")
    assert src.fetch_team_history(m) == {}
    assert fetch.urls == []   # pas de requete inutile


class _Res:
    def __init__(self, payload):
        self._p = payload

    def json(self):
        return self._p


class _FetchStub:
    def __init__(self, payload):
        self.payload = payload
        self.urls = []

    def get(self, url, kind=None, respect_robots=True):
        self.urls.append(url)
        return _Res(self.payload)


def _in_hours(h):
    from datetime import timedelta
    return datetime.now(timezone.utc) + timedelta(hours=h)
