# -*- coding: utf-8 -*-
"""Tests unitaires du moteur (sans reseau)."""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.engine.goals import (build_score_matrix, market_probs_from_matrix,
                                  p_ah_outcome, p_total_outcome, split_quarter)
from footbot.engine.props import PropsModel, p_over
from footbot.engine.strength import TeamProfile, build_profiles
from footbot.models import MatchStats
from footbot.normalize import norm_team, similar


def _std_matrix():
    return build_score_matrix(1.5, 1.2, rho=-0.05)


def test_matrix_sums_to_one():
    m = _std_matrix()
    assert abs(sum(sum(r) for r in m) - 1.0) < 1e-9


def test_1x2_and_totals_consistent():
    probs = market_probs_from_matrix(_std_matrix())
    s = sum(probs["1X2"].values())
    assert abs(s - 1.0) < 1e-9
    for ln, d in probs["TOTAL"].items():
        assert abs(d["OVER"] + d["UNDER"] + d["PUSH"] - 1.0) < 1e-9
    # ligne half : pas de push possible
    assert probs["TOTAL"][2.5]["PUSH"] == 0.0


def test_split_quarter():
    assert split_quarter(2.0) == [(2.0, 1.0)]
    assert split_quarter(2.5) == [(2.5, 1.0)]
    assert split_quarter(2.25) == [(2.0, 0.5), (2.5, 0.5)]
    assert split_quarter(2.75) == [(2.5, 0.5), (3.0, 0.5)]


def test_total_quarter_push_weighted():
    m = _std_matrix()
    d = p_total_outcome(m, 2.25)
    d2 = p_total_outcome(m, 2.0)
    d25 = p_total_outcome(m, 2.5)
    # over(2.25) = moyenne de over(2.0) et over(2.5)
    assert abs(d["OVER"] - 0.5 * (d2["OVER"] + d25["OVER"])) < 1e-9
    # push(2.25) = moitie du push sur la ligne entiere 2
    assert abs(d["PUSH"] - 0.5 * d2["PUSH"]) < 1e-9


def test_ah_level_line():
    m = _std_matrix()
    ah = p_ah_outcome(m, 0.0)
    ph = pa = pd = 0.0
    for h in range(len(m)):
        for a in range(len(m[0])):
            if h > a:
                ph += m[h][a]
            elif h == a:
                pd += m[h][a]
            else:
                pa += m[h][a]
    assert abs(ah["HOME"]["WIN"] - ph) < 1e-9
    assert abs(ah["HOME"]["PUSH"] - pd) < 1e-9
    assert abs(ah["AWAY"]["WIN"] - pa) < 1e-9


def test_props_over_sums_to_one():
    hp = TeamProfile(name="a", corners_for=6.0, corners_against=4.0,
                     shots_for=14.0, shots_against=10.0, sot_for=5.0, sot_against=4.0,
                     yellows=2.4, reds=0.12)
    ap = TeamProfile(name="b", corners_for=4.5, corners_against=5.0,
                     shots_for=11.0, shots_against=13.0, sot_for=4.0, sot_against=5.0,
                     yellows=1.8, reds=0.08)
    pm = PropsModel(hp, ap, referee={"yellows_per_match": 4.2, "reds_per_match": 0.2},
                    referee_weight=0.55)
    d = pm.corners_dist()
    assert abs(sum(d) - 1.0) < 1e-9
    ov = p_over(d, 9.5)
    assert abs(ov["OVER"] + ov["UNDER"] - 1.0) < 1e-9
    yd = pm.yellows_dist()
    oy = p_over(yd, 3.5)
    assert 0.0 < oy["OVER"] < 1.0
    # blend arbitre (poids 0.55) : 0.45*(2.4+1.8) + 0.55*(2*4.2) = 6.51
    assert abs(pm.cards_mean() - (0.45 * 4.2 + 0.55 * 8.4)) < 1e-6


def test_profiles_shrinkage_and_venue_split():
    def rows(team_prefix, n_home, n_away, gf=1.5, ga=1.0, xg=None):
        out = []
        for i in range(n_home):
            out.append(MatchStats(date=f"2026-1{i}-01", league="E0",
                                  opponent_norm=f"{team_prefix}_opp{i}", is_home=True,
                                  goals_for=gf, goals_against=ga, xg_for=xg, xg_against=xg,
                                  corners_for=6.0, corners_against=4.0,
                                  shots_for=15.0, shots_against=9.0,
                                  sot_for=6.0, sot_against=3.0, yellows=2.0, reds=0.0))
        for i in range(n_away):
            out.append(MatchStats(date=f"2026-2{i}-01", league="E0",
                                  opponent_norm=f"{team_prefix}_opp{i}", is_home=False,
                                  goals_for=gf, goals_against=ga, xg_for=xg, xg_against=xg,
                                  corners_for=5.0, corners_against=5.0,
                                  shots_for=12.0, shots_against=11.0,
                                  sot_for=4.0, sot_against=4.0, yellows=1.5, reds=0.0))
        return out

    histories = {"alpha": rows("a", 8, 8, gf=2.0, ga=0.8),
                 "beta": rows("b", 8, 8, gf=1.0, ga=1.4)}
    league_of = {"alpha": "E0", "beta": "E0"}
    profiles = build_profiles(histories, league_of)
    pa, pb = profiles["alpha"], profiles["beta"]
    assert pa.has_venue_split and pb.has_venue_split
    assert pa.att > pb.att          # alpha attaque plus
    assert pa.dfn < pb.dfn          # alpha defend mieux
    assert pa.n == 16 and pb.n == 16
    assert pa.recent_form[0] == "W"


class _Cfg:
    """Config minimale a chemins pointes pour les tests du selector."""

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


class _PropsStub:
    ref = None


def _selector_match(mid):
    from datetime import datetime, timedelta, timezone
    from footbot.models import Match
    return Match(match_id=mid, source="x",
                 kickoff_utc=datetime.now(timezone.utc) + timedelta(hours=5),
                 home="Alpha", away="Beta", home_norm="alpha", away_norm="beta",
                 league="TST")


def _selector_cfg():
    return _Cfg({"analysis": {"min_ev": 0.03, "min_edge": 0.04,
                              "min_completeness": 0.55, "min_history_matches": 6,
                              "kelly_fraction": 0.25, "max_stake_units": 2.0,
                              "max_edge_plausible": 0.20, "max_prob_plausible": 0.90}})


def test_selector_rejects_implausible_edge():
    """Un edge > max_edge_plausible (modele biaise type inter-ligues) => NO-BET."""
    from footbot.engine.selector import select_best
    probs = market_probs_from_matrix(build_score_matrix(2.8, 0.5, rho=-0.05))
    quotes = {("1X2", None, "HOME"): {"odds": 4.50, "bookmaker": "BK", "source": "src"}}
    analysis, rec = select_best(
        _selector_match("t1"), None, probs, _PropsStub(), quotes, _selector_cfg(),
        completeness=0.8, risks=[], missing=[], evidence=[],
        n_history_home=10, n_history_away=10)
    assert rec is None, "edge ~+45% doit etre refuse"
    assert analysis.no_bet_reason and "desaccord" in analysis.no_bet_reason


def test_selector_accepts_reasonable_edge():
    """Un edge plausible (~8%) avec marche cote passe les gates."""
    from footbot.engine.selector import select_best
    probs = market_probs_from_matrix(build_score_matrix(1.6, 1.1, rho=-0.05))
    p_home = probs["1X2"]["HOME"]
    odds = max(1.15, round(1.0 / (p_home - 0.08), 2))   # edge ~8%
    quotes = {("1X2", None, "HOME"): {"odds": odds, "bookmaker": "BK", "source": "src"}}
    analysis, rec = select_best(
        _selector_match("t2"), None, probs, _PropsStub(), quotes, _selector_cfg(),
        completeness=0.8, risks=[], missing=[], evidence=[],
        n_history_home=10, n_history_away=10)
    assert rec is not None, "edge ~8% doit produire une reco"
    assert rec.market_key == "1X2" and rec.edge <= 0.20


def test_normalize():
    assert norm_team("Man United") == "manchester utd"
    assert norm_team("Manchester United") == "manchester utd"
    assert norm_team("Wolverhampton") == norm_team("Wolves")
    assert norm_team("Paris Saint-Germain") == norm_team("PSG")
    assert similar("manchester utd", "manchester united") > 0.7
