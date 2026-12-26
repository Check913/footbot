# -*- coding: utf-8 -*-
"""Combiné cote >= 10 : gates par jambe, gates du combiné, refus si non conforme."""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.config import Config
from footbot.db import DB
from footbot.engine.combo import (ComboLeg, build_combo, combo_metrics,
                                  leg_eligible, select_combo)

NOW = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)


def _leg(**kw):
    ko = kw.pop("kickoff_utc", NOW + timedelta(hours=24))
    base = dict(match_id="m:1", match_label="A - B", league="Premier League (ANG)",
                kickoff_utc=ko, market_key="AH", selection="A handicap +0.0",
                odds=2.40, model_prob=0.47, ev=0.128, edge=0.0533,
                confidence=0.80, value_score=85.0, bookmaker="Pinnacle",
                strong=True, verdict="CONFIRM")
    base.update(kw)
    return ComboLeg(**base)


def test_combo_metrics_formula():
    legs = [_leg(odds=2.0, model_prob=0.5, ev=0.0), _leg(odds=3.0, model_prob=0.4, ev=0.2)]
    odds, prob, ev, edge = combo_metrics(legs)
    assert abs(odds - 6.0) < 1e-9
    assert abs(prob - 0.2) < 1e-9
    assert abs(ev - (1.0 * 1.2 - 1.0)) < 1e-9
    assert abs(edge - (0.2 - 1.0 / 6.0)) < 1e-9


def test_leg_gates_reject_non_conforming():
    cfg = Config("absent.json")
    assert leg_eligible(_leg(), cfg, NOW) is True
    assert leg_eligible(_leg(strong=False), cfg, NOW) is False
    assert leg_eligible(_leg(verdict="DEMOTE"), cfg, NOW) is False
    assert leg_eligible(_leg(ev=0.02), cfg, NOW) is False
    assert leg_eligible(_leg(edge=0.01), cfg, NOW) is False
    assert leg_eligible(_leg(confidence=0.50), cfg, NOW) is False
    assert leg_eligible(_leg(model_prob=0.20), cfg, NOW) is False
    assert leg_eligible(_leg(odds=4.20), cfg, NOW) is False
    assert leg_eligible(_leg(bookmaker=""), cfg, NOW) is False
    assert leg_eligible(_leg(value_score=40.0), cfg, NOW) is False
    # fenetre horaire : deja commencee / trop lointaine
    assert leg_eligible(_leg(kickoff_utc=NOW + timedelta(minutes=30)), cfg, NOW) is False
    assert leg_eligible(_leg(kickoff_utc=NOW + timedelta(hours=48)), cfg, NOW) is False


def test_select_combo_builds_odds_ten_plus():
    cfg = Config("absent.json")
    legs = [
        _leg(match_id="m:1", odds=2.40, model_prob=0.47, ev=0.128, edge=0.0533),
        _leg(match_id="m:2", odds=1.90, model_prob=0.58, ev=0.102, edge=0.0537),
        _leg(match_id="m:3", odds=2.90, model_prob=0.42, ev=0.218, edge=0.0752),
    ]
    combo = select_combo(legs, cfg, now=NOW)
    assert combo is not None
    assert len(combo.legs) == 3
    assert combo.odds >= 10.0
    assert combo.model_prob >= 0.08
    assert combo.ev >= 0.05
    assert len({l.match_id for l in combo.legs}) == 3
    assert 0.0 < combo.stake_units <= 0.5


def test_select_combo_refuses_when_odds_cannot_reach_target():
    cfg = Config("absent.json")
    legs = [
        _leg(match_id="m:1", odds=1.60, model_prob=0.66, ev=0.056, edge=0.035),
        _leg(match_id="m:2", odds=1.55, model_prob=0.66, ev=0.023, edge=0.015),
    ]
    # aucune combinaison n'atteint une cote >= 10 -> refus (pas de pari force)
    assert select_combo(legs, cfg, now=NOW) is None


def test_select_combo_refuses_with_single_eligible_leg():
    cfg = Config("absent.json")
    legs = [_leg(match_id="m:1"), _leg(match_id="m:2", strong=False)]
    assert select_combo(legs, cfg, now=NOW) is None


def test_one_leg_per_match_max():
    cfg = Config("absent.json")
    # 2 jambes sur le meme match ne peuvent pas former un combiné
    same = [
        _leg(match_id="m:1", market_key="AH", odds=2.40),
        _leg(match_id="m:1", market_key="TOTAL", odds=2.40, selection="Over 2.5"),
        _leg(match_id="m:2", odds=2.40),
    ]
    combo = select_combo(same, cfg, now=NOW)
    assert combo is None or len({l.match_id for l in combo.legs}) == len(combo.legs)


def test_build_combo_from_db(tmp_path):
    cfg = Config("absent.json")
    db = DB(str(tmp_path / "t.sqlite3"))
    for i in (1, 2, 3):
        mid = "espn:%d" % i
        ko = (NOW + timedelta(hours=6 + i)).isoformat()
        db.exec("INSERT INTO matches (match_id, source, kickoff_utc, home, away, "
                "home_norm, away_norm, league, league_label, status) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (mid, "espn", ko, "Home %d" % i, "Away %d" % i,
                 "home %d" % i, "away %d" % i, "eng.1", "Premier League (ANG)", "scheduled"))
        payload = {"bookmaker": "Pinnacle",
                   "conscience": {"verdict": "CONFIRM", "strong": True,
                                  "value_score": 85.0}}
        db.exec("INSERT INTO recommendations (match_id, market_key, line, selection, "
                "odds, model_prob, edge, ev, confidence, stake_units, payload, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, "AH", 0.0, "Home %d handicap +0.0" % i, 2.4, 0.47,
                 0.0533, 0.128, 0.80, 0.4, json.dumps(payload), ko))
    combo = build_combo(db, cfg, log=None, now=NOW)
    assert combo is not None
    assert combo.odds >= 10.0
    assert len(combo.legs) >= 2


def test_build_combo_refuses_when_no_strong_leg(tmp_path):
    cfg = Config("absent.json")
    db = DB(str(tmp_path / "t2.sqlite3"))
    for i in (1, 2, 3):
        mid = "espn:%d" % i
        ko = (NOW + timedelta(hours=6 + i)).isoformat()
        db.exec("INSERT INTO matches (match_id, source, kickoff_utc, home, away, "
                "home_norm, away_norm, league, league_label, status) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (mid, "espn", ko, "Home %d" % i, "Away %d" % i,
                 "home %d" % i, "away %d" % i, "eng.1", "Premier League (ANG)", "scheduled"))
        payload = {"bookmaker": "Pinnacle",
                   "conscience": {"verdict": "CONFIRM", "strong": False,
                                  "value_score": 70.0}}
        db.exec("INSERT INTO recommendations (match_id, market_key, line, selection, "
                "odds, model_prob, edge, ev, confidence, stake_units, payload, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, "AH", 0.0, "Home %d handicap +0.0" % i, 2.4, 0.47,
                 0.0533, 0.128, 0.80, 0.4, json.dumps(payload), ko))
    assert build_combo(db, cfg, log=None, now=NOW) is None


def test_select_combo_refuses_ev_above_ceiling(tmp_path):
    """EV conjointe aberrante (> combo.max_ev 0.80) = probabilites du modele
    surconfiantes : on refuse le combine plutot que d'envoyer un pari trop beau."""
    cfg = Config("absent.json")
    legs = [
        _leg(match_id="m:%d" % i, odds=2.90, model_prob=0.47, ev=0.363,
             edge=0.47 - 1.0 / 2.90)
        for i in (1, 2, 3)
    ]
    odds, prob, ev, edge = combo_metrics(legs)
    assert ev > 0.80
    assert select_combo(legs, cfg, now=NOW) is None
    # plafond releve dans une config temporaire -> le combine redevient admissible
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps({"combo": {"max_ev": 5.0}}), encoding="utf-8")
    combo = select_combo(legs, Config(str(p)), now=NOW)
    assert combo is not None
    assert combo.ev > 0.80
    assert combo.odds >= 10.0
