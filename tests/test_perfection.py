# -*- coding: utf-8 -*-
"""Non-régression + nouveaux comportements issus de l'audit « perfection » :
- résolution des matchs passés 'live' (pending_outcomes)
- demi-absences conservées (count_absences / absence_factors en float)
- règlement des lignes en quart pour TOTAL / TEAM_TOTAL
- convention AH « par équipe » cohérente entre sources, modèle et règlement
- saison football-data dynamique (rollover)
- de-vig (proportionnel / puissance / Shin), consensus multi-books, ancrage marché
- décroissance temporelle des profils d'équipe
"""
import math
import os
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.db import DB
from footbot.engine.absences import absence_factors, count_absences
from footbot.engine.goals import build_score_matrix, market_probs_from_matrix
from footbot.engine.market import (anchor_prob, canonical_line, consensus_from_quotes,
                                   devig, devig_power, devig_proportional, devig_shin)
from footbot.engine.selector import _model_prob
from footbot.engine.strength import build_profiles
from footbot.models import Match, MatchStats
from footbot.pipeline import _hit_of
from footbot.sources.fdata import FdataSource, season_code


# ---------------- absences ----------------
def test_count_absences_keeps_half_absences():
    inj = {"arsenal": [
        {"player": "A", "status": "Out"},
        {"player": "B", "status": "Questionable"},
        {"player": "C", "status": "Suspended"},
    ]}
    # 1 + 0.5 + 1 = 2.5 : l'arrondi bancaire précédent renvoyait 2
    assert count_absences(inj, "arsenal") == 2.5


def test_absence_factors_accepts_half_counts():
    fh, fa = absence_factors(0.5, 0.0)
    assert abs(fh - 0.985) < 1e-9
    # le soulagement adverse s'applique aussi (0.5 * 0.015)
    assert abs(fa - 1.0075) < 1e-9
    # combinaison demi-absences : 1.5 indisponibles côté domicile
    fh, fa = absence_factors(1.5, 0.5)
    assert abs(fh - (1.0 - 0.030 * 1.5 + 0.015 * 0.5)) < 1e-9
    assert abs(fa - (1.0 - 0.030 * 0.5 + 0.015 * 1.5)) < 1e-9


# ---------------- resultats des matchs 'live' ----------------
def test_pending_outcomes_includes_live_matches(tmp_path):
    db = DB(str(tmp_path / "t.sqlite3"))
    past = datetime.now(timezone.utc) - timedelta(hours=3)
    m_live = Match(match_id="live:1", source="t", kickoff_utc=past,
                   home="Alpha", away="Beta", home_norm="alpha", away_norm="beta",
                   league="E0", status="live")
    m_sched = Match(match_id="sched:1", source="t", kickoff_utc=past,
                    home="Gamma", away="Delta", home_norm="gamma", away_norm="delta",
                    league="E0", status="scheduled")
    db.upsert_match(m_live)
    db.upsert_match(m_sched)
    ids = [r["match_id"] for r in db.pending_outcomes(
        datetime.now(timezone.utc).isoformat())]
    assert "live:1" in ids and "sched:1" in ids
    # un match déjà résolu n'est plus en attente
    db.save_outcome("live:1", 2, 1)
    ids = [r["match_id"] for r in db.pending_outcomes(
        datetime.now(timezone.utc).isoformat())]
    assert "live:1" not in ids


# ---------------- règlement des marchés ----------------
def test_hit_of_quarter_totals():
    # OVER 2.25 avec 2 buts : demi-mise push sur 2.0 + demi-mise perdue sur 2.5
    assert _hit_of("TOTAL", 2.25, "OVER", 2, 0) == 0.25
    assert _hit_of("TOTAL", 2.25, "UNDER", 2, 0) == 0.75
    # 3 buts : OVER 2.75 = moitié gagnée (2.5) + moitié push (3.0)
    assert _hit_of("TOTAL", 2.75, "OVER", 3, 0) == 0.75
    assert _hit_of("TOTAL", 2.75, "UNDER", 2, 0) == 1.0
    # lignes entières / demi inchangées
    assert _hit_of("TOTAL", 2.5, "OVER", 3, 0) == 1.0
    assert _hit_of("TOTAL", 3.0, "OVER", 3, 0) == 0.5
    # équipe à domicile : 1 but sur 1.25
    assert _hit_of("TEAM_TOTAL_HOME", 1.25, "OVER", 1, 0) == 0.25
    assert _hit_of("TEAM_TOTAL_HOME", 1.25, "UNDER", 1, 0) == 0.75
    # équipe extérieure : 2 buts sur 1.75 = moitié gagnée (1.5) + moitié push (2.0)
    assert _hit_of("TEAM_TOTAL_AWAY", 1.75, "OVER", 0, 2) == 0.75


def test_hit_of_ah_away_uses_bet_team_handicap():
    # AWAY +0.5 (ligne par équipe) : un nul est gagné
    assert _hit_of("AH", 0.5, "AWAY", 1, 1) == 1.0
    # AWAY -0.5 : victoire extérieure par 1 but gagnée, nul perdu
    assert _hit_of("AH", -0.5, "AWAY", 1, 2) == 1.0
    assert _hit_of("AH", -0.5, "AWAY", 1, 1) == 0.0
    # AWAY -0.25 sur un nul : moitié perdue (-0.5) + moitié push (0.0)
    assert _hit_of("AH", -0.25, "AWAY", 1, 1) == 0.25
    # AWAY +0.25 sur un nul : moitié gagnée (+0.5) + moitié push (0.0)
    assert _hit_of("AH", 0.25, "AWAY", 1, 1) == 0.75
    # HOME : sur un nul, +0.25 = moitié gagnée (+0.5) + moitié push (0.0)
    assert _hit_of("AH", -0.25, "HOME", 1, 0) == 1.0
    assert _hit_of("AH", 0.25, "HOME", 1, 1) == 0.75


def test_model_prob_ah_away_reads_minus_line_node():
    m = build_score_matrix(1.5, 1.2, rho=-0.05)
    probs = market_probs_from_matrix(m)
    p_home_win = probs["1X2"]["HOME"]
    # cote AWAY +0.5 (ligne de l'équipe extérieure) = 1 - P(victoire domicile)
    p_away_05 = _model_prob(probs, "AH", 0.5, "AWAY")
    assert abs(p_away_05 - (1.0 - p_home_win)) < 1e-9
    # l'ancienne lecture (nœud +0.5 pour AWAY) donnait P(away gagne par 2+) :
    # beaucoup plus faible -> edge fantôme sur les favoris extérieurs
    buggy = probs["AH"][0.5]["AWAY"]
    assert p_away_05 > buggy["WIN"] + 0.5 * buggy["PUSH"] + 0.1
    # HOME inchangé
    assert _model_prob(probs, "AH", -0.5, "HOME") == probs["AH"][-0.5]["HOME"]["WIN"]


def test_fdata_quotes_ah_lines_are_per_team():
    row = {"Div": "E0", "Date": "23/12/2026", "Time": "20:00",
           "HomeTeam": "Alpha", "AwayTeam": "Beta",
           "B365H": "2.10", "B365D": "3.40", "B365A": "3.60",
           "B365>2.5": "1.90", "B365<2.5": "1.90",
           "AHh": "-0.5", "B365AHH": "1.95", "B365AHA": "1.90"}
    qs = FdataSource.quotes_from_row("fd:E0#x#alpha#beta", row)
    ah = {(round(q.line, 2), q.outcome): q.decimal_odds for q in qs if q.market_key == "AH"}
    # ligne DOMICILE = AHh, ligne AWAY = -AHh (handicap de l'équipe extérieure)
    assert ah[(-0.5, "HOME")] == 1.95
    assert ah[(0.5, "AWAY")] == 1.90
    # les deux côtés se regroupent sous la même ligne canonique (perspective domicile)
    assert canonical_line("AH", 0.5, "AWAY") == -0.5
    assert canonical_line("AH", -0.5, "HOME") == -0.5


# ---------------- saison football-data dynamique ----------------
def test_season_code_rolls_over_in_july():
    assert season_code(date(2026, 12, 23)) == "2627"
    assert season_code(date(2027, 6, 30)) == "2627"
    assert season_code(date(2027, 7, 1)) == "2728"
    assert season_code(date(2026, 6, 15)) == "2526"


# ---------------- de-vig / consensus / ancrage ----------------
def test_devig_proportional_recovers_exact_fair_probs():
    fair = {"HOME": 0.50, "DRAW": 0.25, "AWAY": 0.25}
    margin = 1.06
    odds = {k: 1.0 / (p * margin) for k, p in fair.items()}
    p = devig_proportional(odds)
    for k in fair:
        assert abs(p[k] - fair[k]) < 1e-9


def test_devig_power_and_shin_normalise_and_respect_favourite():
    odds = {"HOME": 1.80, "DRAW": 3.60, "AWAY": 4.50}   # implicites ~0.556/0.278/0.222
    impl = {k: 1.0 / v for k, v in odds.items()}
    assert sum(impl.values()) > 1.0
    for fn in (devig_power, devig_shin):
        p = fn(odds)
        assert abs(sum(p.values()) - 1.0) < 1e-6
        # le favori reste le favori, l'outsider reste l'outsider
        assert p["HOME"] > p["DRAW"] > p["AWAY"]
        # puisqu'il y a de la marge, la proba du favori est ramenée sous l'implicite
        assert p["HOME"] < impl["HOME"]


def test_devig_two_way_equal_odds_is_half_half():
    for fn in (devig_proportional, devig_power, devig_shin):
        p = fn({"OVER": 2.0, "UNDER": 2.0})
        assert abs(p["OVER"] - 0.5) < 1e-9 and abs(p["UNDER"] - 0.5) < 1e-9


def test_devig_edge_cases():
    assert devig({"HOME": 1.0}, "power") is None          # cote invalide
    assert devig({"A": 2.0}, "shin") is None              # une seule issue
    # sans marge (somme <= 1) toutes les méthodes restent saines
    p = devig_power({"OVER": 2.10, "UNDER": 2.10})
    assert abs(p["OVER"] - 0.5) < 1e-9


def test_consensus_excludes_pseudo_books_and_normalises():
    quotes = []
    for book, tri in {"B365": (2.00, 3.60, 4.00), "BFE": (2.05, 3.50, 3.90),
                      "Max": (2.30, 4.10, 4.60), "Avg": (2.02, 3.55, 3.95)}.items():
        for out, od in zip(("HOME", "DRAW", "AWAY"), tri):
            quotes.append({"market_key": "1X2", "line": None, "outcome": out,
                           "decimal_odds": od, "bookmaker": book})
    c = consensus_from_quotes(quotes)
    s = c[("1X2", None, "HOME")] + c[("1X2", None, "DRAW")] + c[("1X2", None, "AWAY")]
    assert abs(s - 1.0) < 1e-9
    # Max/Avg ne sont pas des books jouables : le consensus doit rester
    # sur B365+BFE, donc une proba HOME plus haute que le devig de « Max »
    max_only = consensus_from_quotes(
        [q for q in quotes if q["bookmaker"] == "Max"])
    assert max_only == {}   # seul pseudo-book -> aucun consensus
    assert c[("1X2", None, "HOME")] > 0.45


def test_consensus_ah_groups_both_sides_under_home_line():
    quotes = []
    for book, (h, a) in {"B365": (1.85, 2.00), "BFE": (1.88, 1.97)}.items():
        quotes.append({"market_key": "AH", "line": -0.5, "outcome": "HOME",
                       "decimal_odds": h, "bookmaker": book})
        quotes.append({"market_key": "AH", "line": 0.5, "outcome": "AWAY",
                       "decimal_odds": a, "bookmaker": book})
    c = consensus_from_quotes(quotes)
    assert ("AH", -0.5, "HOME") in c and ("AH", -0.5, "AWAY") in c
    assert abs(c[("AH", -0.5, "HOME")] + c[("AH", -0.5, "AWAY")] - 1.0) < 1e-9
    assert c[("AH", -0.5, "HOME")] > c[("AH", -0.5, "AWAY")]


def test_anchor_prob_shrinks_in_log_odds():
    p = anchor_prob(0.70, 0.50, 0.25)
    assert 0.50 < p < 0.70
    assert anchor_prob(0.70, 0.50, 0.0) == 0.70
    assert abs(anchor_prob(0.70, None, 0.25) - 0.70) < 1e-12
    # symétrie : ancrer 0.7 vers 0.5 = 1 - ancrer 0.3 vers 0.5
    assert abs(anchor_prob(0.70, 0.50, 0.25) + anchor_prob(0.30, 0.50, 0.25) - 1.0) < 1e-12
    # poids 1 -> proba marché
    assert abs(anchor_prob(0.90, 0.40, 1.0) - 0.40) < 1e-9


# ---------------- décroissance temporelle des profils ----------------
def _team_history(team, day_starts, gfs, gas):
    rows = []
    for i, (d, gf, ga) in enumerate(zip(day_starts, gfs, gas)):
        rows.append(MatchStats(date=d.isoformat(), league="E0", opponent_norm=f"opp{i}",
                               is_home=True, goals_for=gf, goals_against=ga,
                               xg_for=None, xg_against=None))
    return rows


def test_form_half_life_weights_recent_matches_more():
    base = date(2026, 8, 1)
    days = [base + timedelta(days=4 * i) for i in range(10)]
    # 5 vieux matchs à 1 but, 5 récents à 3 buts
    gfs = [1.0] * 5 + [3.0] * 5
    gas = [1.0] * 10
    hist = {"alpha": _team_history("alpha", days, gfs, gas),
            "beta": _team_history("beta", days, [1.0] * 10, [1.0] * 10)}
    league = {"alpha": "E0", "beta": "E0"}
    flat = build_profiles(hist, league)
    decayed = build_profiles(hist, league, half_life_days=20.0)
    assert decayed["alpha"].att > flat["alpha"].att
    # half_life désactivée = comportement historique strictement identique
    off = build_profiles(hist, league, half_life_days=0.0)
    assert abs(off["alpha"].att - flat["alpha"].att) < 1e-12
    # les profils de l'adversaire (jamais de 3 buts) ne bougent pas dans le sens inverse
    assert abs(decayed["beta"].att - flat["beta"].att) < 0.08
