# -*- coding: utf-8 -*-
"""Audit anti-hallucination : recalcul independant EV/edge + bornes.""" 
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.config import Config
from footbot.engine.audit import audit_recommendation, recompute
from footbot.models import Recommendation


def _rec(**kw):
    p = kw.get("model_prob", 0.40)
    o = kw.get("odds", 2.90)
    ev = kw.pop("ev", p * o - 1.0)
    edge = kw.pop("edge", p - 1.0 / o)
    base = dict(
        match_id="m:1", match_label="A - B",
        kickoff_utc=datetime(2026, 12, 26, 15, 0, tzinfo=timezone.utc),
        league_label="Premier League (ANG)", market_key="AH",
        selection="A handicap asiatique +0.0", line=0.0, odds=o,
        model_prob=p, edge=edge, ev=ev, confidence=0.80,
        stake_units=0.40, bookmaker="Pinnacle")
    base.update(kw)
    return Recommendation(**base)


def test_recompute_matches_formula():
    p, o = 0.40, 2.90
    ev, edge = recompute(_rec(model_prob=p, odds=o))
    assert abs(ev - (p * o - 1.0)) < 1e-12
    assert abs(edge - (p - 1.0 / o)) < 1e-12


def test_valid_recommendation_passes():
    cfg = Config("absent.json")
    assert audit_recommendation(_rec(), cfg) == []


def test_wrong_ev_is_caught():
    cfg = Config("absent.json")
    r = _rec(model_prob=0.40, odds=2.90, ev=0.99)
    issues = audit_recommendation(r, cfg)
    assert any("EV affichee" in i for i in issues), issues


def test_wrong_edge_is_caught():
    cfg = Config("absent.json")
    r = _rec(model_prob=0.40, odds=2.90, edge=0.30)
    issues = audit_recommendation(r, cfg)
    assert any("edge affiche" in i for i in issues), issues


def test_edge_above_plausible_bound_is_caught():
    cfg = Config("absent.json")
    # p=0.60 @4.00 -> edge 35% > borne 20%
    r = _rec(model_prob=0.60, odds=4.00)
    issues = audit_recommendation(r, cfg)
    assert any("borne" in i for i in issues), issues


def test_prob_above_plausible_bound_is_caught():
    cfg = Config("absent.json")
    r = _rec(model_prob=0.90, odds=1.20)
    issues = audit_recommendation(r, cfg)
    assert any("proba modele" in i for i in issues), issues


def test_low_odds_is_caught():
    cfg = Config("absent.json")
    r = _rec(model_prob=0.80, odds=1.10)
    issues = audit_recommendation(r, cfg)
    assert any("cote" in i for i in issues), issues


def test_missing_bookmaker_is_caught():
    cfg = Config("absent.json")
    r = _rec(bookmaker="")
    issues = audit_recommendation(r, cfg)
    assert any("bookmaker" in i for i in issues), issues


def test_bad_confidence_and_stake_are_caught():
    cfg = Config("absent.json")
    assert any("confiance" in i for i in audit_recommendation(_rec(confidence=1.4), cfg))
    assert any("mise" in i for i in audit_recommendation(_rec(stake_units=9.0), cfg))


def test_unknown_market_is_caught():
    cfg = Config("absent.json")
    issues = audit_recommendation(_rec(market_key="BOOKINGS"), cfg)
    assert any("marche inconnu" in i for i in issues), issues


def test_nan_values_are_caught():
    cfg = Config("absent.json")
    issues = audit_recommendation(_rec(model_prob=float("nan")), cfg)
    assert issues and "non finies" in issues[0]
