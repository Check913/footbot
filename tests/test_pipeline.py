# -*- coding: utf-8 -*-
"""Tests d'integration du pipeline et du selecteur (sans reseau)."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.config import Config
from footbot.db import DB
from footbot.models import Match, MatchStats, Quote
from footbot.engine.goals import build_score_matrix, market_probs_from_matrix
from footbot.engine.props import PropsModel
from footbot.engine.selector import select_best
from footbot.engine.strength import TeamProfile, build_profiles


class _Cfg(dict):
    def get(self, path, default=None):
        cur = self
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur


def _cfg(**over):
    base = _Cfg({"analysis": {"min_ev": 0.03, "min_edge": 0.04, "min_completeness": 0.55,
                              "min_history_matches": 6, "kelly_fraction": 0.25,
                              "max_stake_units": 2.0}})
    for k, v in over.items():
        base[k] = v
    return base


def _match():
    return Match(match_id="t:1", source="t", kickoff_utc=None,
                 home="Alpha", away="Beta", home_norm="alpha", away_norm="beta",
                 league="E0", league_label="Premier League (ANG)")


def _quotes(match_id):
    now_q = []
    for book, odds in (("B365", 2.10), ("Avg", 2.05)):
        now_q.append(Quote(match_id, "1X2", None, "HOME", odds, book, "t"))
    now_q.append(Quote(match_id, "TOTAL", 2.5, "OVER", 1.95, "B365", "t"))
    return {(q.market_key, q.line, q.outcome): {"market_key": q.market_key, "line": q.line,
                                                "outcome": q.outcome, "odds": q.decimal_odds,
                                                "bookmaker": q.bookmaker, "source": q.source}
            for q in now_q}


def _histories():
    def mk(team, i, is_home, gf, ga):
        return MatchStats(date=f"2026-1{i:02d}-01", league="E0", opponent_norm=f"opp{i}",
                          is_home=is_home, goals_for=gf, goals_against=ga,
                          xg_for=gf, xg_against=ga, shots_for=13.0, shots_against=11.0,
                          sot_for=5.0, sot_against=4.0, corners_for=6.0, corners_against=5.0,
                          yellows=2.0, reds=0.0)
    return {"alpha": [mk("alpha", i, True, 2.0, 0.7) for i in range(10)],
            "beta": [mk("beta", i, False, 0.9, 1.6) for i in range(10)]}


def test_selector_picks_best_ev():
    cfg = _cfg()
    m = _match()
    profiles = build_profiles(_histories(), {"alpha": "E0", "beta": "E0"})
    hp, ap = profiles["alpha"], profiles["beta"]
    matrix = build_score_matrix(1.9, 0.9)
    probs = market_probs_from_matrix(matrix)
    quotes = _quotes(m.match_id)
    # cote OVER 2.5 volontairement tres genereuse -> EV eleve attendu
    quotes[("TOTAL", 2.5, "OVER")]["odds"] = 3.20
    props = PropsModel(hp, ap)
    kinds = ["history", "odds", "xg", "corners", "cards", "shots",
             "referee", "injuries", "lineups", "rest"]
    analysis, rec = select_best(m, matrix, probs, props, quotes, cfg,
                                completeness=0.98, risks=[], missing=[],
                                evidence=[], n_history_home=10, n_history_away=10)
    assert analysis.no_bet_reason is None
    assert rec is not None
    assert rec.market_key in ("TOTAL", "1X2")
    assert rec.ev is not None and rec.ev >= cfg.get("analysis.min_ev")
    assert rec.best_book_check_ok if hasattr(rec, "best_book_check_ok") else True
    # le meilleur pick doit avoir l'EV max parmi les qualifiables
    evs = [e.ev for e in analysis.markets if e.playable and e.ev is not None]
    assert rec.ev >= max(evs) - 1e-9


def test_selector_no_bet_when_incomplete():
    cfg = _cfg()
    m = _match()
    profiles = build_profiles(_histories(), {"alpha": "E0", "beta": "E0"})
    matrix = build_score_matrix(1.8, 1.0)
    probs = market_probs_from_matrix(matrix)
    analysis, rec = select_best(m, matrix, probs, PropsModel(profiles["alpha"], profiles["beta"]),
                                {}, cfg, completeness=0.30, risks=["x"], missing=["cotes"],
                                evidence=[], n_history_home=10, n_history_away=10)
    assert rec is None
    assert analysis.no_bet_reason and "complétude" in analysis.no_bet_reason


def test_selector_no_bet_without_history():
    cfg = _cfg()
    m = _match()
    matrix = build_score_matrix(1.5, 1.2)
    probs = market_probs_from_matrix(matrix)
    analysis, rec = select_best(m, matrix, probs, PropsModel(TeamProfile("alpha"), TeamProfile("beta")),
                                _quotes(m.match_id), cfg, completeness=0.9,
                                risks=[], missing=[], evidence=[],
                                n_history_home=2, n_history_away=10)
    assert rec is None
    assert "historique" in analysis.no_bet_reason


def test_db_roundtrip(tmp_path=None):
    db = DB(os.path.join(os.path.dirname(__file__), "..", "data_test", "t.sqlite3"))
    m = _match()
    from datetime import datetime as dt
    m.kickoff_utc = dt.now(timezone.utc) + timedelta(hours=5)
    db.upsert_match(m)
    rows = db.matches_in_window((dt.now(timezone.utc) - timedelta(hours=1)).isoformat(),
                                (dt.now(timezone.utc) + timedelta(hours=8)).isoformat())
    assert any(r["match_id"] == "t:1" for r in rows)
    n = db.save_quotes([Quote("t:1", "1X2", None, "HOME", 2.10, "B365", "t")])
    assert n == 1
    best = db.best_quotes("t:1")
    assert best[("1X2", None, "HOME")]["odds"] == 2.10
