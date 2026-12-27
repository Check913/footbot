# -*- coding: utf-8 -*-
"""Tests de tools/backtest.py (hors-ligne) :
  - reglement des paris : 1X2, BTTS, TOTAL/AH avec lignes entieres, demi et quart
    (push, demi-gain, demi-perte) ;
  - walk-forward strict : les probabilites d'un match du jour J ne dependent pas
    des matchs posterieurs (profils ET Elo interne), et le compteur Elo d'une
    equipe est nul avant son premier match joue ;
  - le blend Elo ne s'applique qu'une fois les deux equipes matures ;
  - log-loss / Brier : valeurs de reference sur des cas connus.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.backtest import (WalkForwardCalibrator, _logloss_brier, _temp_cat,
                            evaluate_1x2, make_cfg, parse_row_match,
                            run_model_pass, run_select_pass, settle_units,
                            temp_probs)


# ---------------------------------------------------------------------------
# reglement des paris
# ---------------------------------------------------------------------------
def test_settle_units_1x2_and_btts():
    assert settle_units("1X2", None, "HOME", 2, 0, 2.0) == pytest.approx(1.0)
    assert settle_units("1X2", None, "HOME", 0, 0, 2.0) == pytest.approx(-1.0)
    assert settle_units("1X2", None, "DRAW", 0, 0, 3.5) == pytest.approx(2.5)
    assert settle_units("1X2", None, "AWAY", 0, 1, 4.0) == pytest.approx(3.0)
    assert settle_units("BTTS", None, "YES", 1, 1, 1.8) == pytest.approx(0.8)
    assert settle_units("BTTS", None, "YES", 1, 0, 1.8) == pytest.approx(-1.0)
    assert settle_units("BTTS", None, "NO", 1, 0, 1.8) == pytest.approx(0.8)
    # cote invalide ou marche non reglable sur les buts
    assert settle_units("1X2", None, "HOME", 1, 0, 1.0) is None
    assert settle_units("CORNERS", 8.5, "OVER", 1, 0, 1.9) is None
    assert settle_units("1X2", None, "HOME", None, 0, 1.9) is None


def test_settle_units_total_lines_half_and_quarter():
    # demi-ligne : jamais de push
    assert settle_units("TOTAL", 2.5, "OVER", 2, 1, 2.0) == pytest.approx(1.0)
    assert settle_units("TOTAL", 2.5, "UNDER", 2, 1, 2.0) == pytest.approx(-1.0)
    assert settle_units("TOTAL", 2.5, "UNDER", 1, 0, 2.0) == pytest.approx(1.0)
    # ligne entiere : push
    assert settle_units("TOTAL", 2.0, "OVER", 2, 0, 2.0) == pytest.approx(0.0)
    assert settle_units("TOTAL", 2.0, "UNDER", 2, 0, 2.0) == pytest.approx(0.0)
    assert settle_units("TOTAL", 2.0, "OVER", 2, 1, 2.0) == pytest.approx(1.0)
    # quart 2.25 : 3 buts -> gain plein ; 2 buts -> demi-perte (OVER) / demi-gain (UNDER)
    assert settle_units("TOTAL", 2.25, "OVER", 2, 1, 2.0) == pytest.approx(1.0)
    assert settle_units("TOTAL", 2.25, "OVER", 2, 0, 2.0) == pytest.approx(-0.5)
    assert settle_units("TOTAL", 2.25, "UNDER", 2, 0, 2.0) == pytest.approx(0.5)
    assert settle_units("TOTAL", 2.25, "UNDER", 2, 1, 2.0) == pytest.approx(-1.0)
    # quart 2.75 : 3 buts -> demi-gain (OVER)
    assert settle_units("TOTAL", 2.75, "OVER", 2, 1, 2.0) == pytest.approx(0.5)
    # equipe : seule son equipe compte
    assert settle_units("TEAM_TOTAL_HOME", 1.5, "OVER", 2, 0, 2.0) == pytest.approx(1.0)
    assert settle_units("TEAM_TOTAL_AWAY", 1.5, "OVER", 2, 1, 2.0) == pytest.approx(-1.0)


def test_settle_units_ah_lines():
    # handicap demi : -0.5 dom gagne si dom gagne
    assert settle_units("AH", -0.5, "HOME", 1, 0, 1.9) == pytest.approx(0.9)
    assert settle_units("AH", -0.5, "HOME", 0, 0, 1.9) == pytest.approx(-1.0)
    # handicap entier : push si marge exacte
    assert settle_units("AH", -1.0, "HOME", 1, 0, 1.9) == pytest.approx(0.0)
    assert settle_units("AH", -1.0, "HOME", 2, 0, 1.9) == pytest.approx(0.9)
    assert settle_units("AH", -1.0, "HOME", 0, 0, 1.9) == pytest.approx(-1.0)
    # quart -0.75 dom : 1-0 -> mi-push (-1.0) + mi-gain (-0.5) ; 0-0 -> perte pleine
    assert settle_units("AH", -0.75, "HOME", 1, 0, 2.0) == pytest.approx(0.5)
    assert settle_units("AH", -0.75, "HOME", 0, 0, 2.0) == pytest.approx(-1.0)
    # handicap +0.25 ext : match nul -> mi-push (0.0) + mi-gain (+0.5)
    assert settle_units("AH", 0.25, "AWAY", 1, 1, 1.9) == pytest.approx(0.45)
    assert settle_units("AH", 0.25, "AWAY", 2, 0, 1.9) == pytest.approx(-1.0)
    # handicap 1.5 dom : 2-0 -> marge 0.5 -> gain ; 1-0 -> perte
    assert settle_units("AH", -1.5, "HOME", 2, 0, 1.9) == pytest.approx(0.9)
    assert settle_units("AH", -1.5, "HOME", 1, 0, 1.9) == pytest.approx(-1.0)


# ---------------------------------------------------------------------------
# jeu de donnees synthetique (4 equipes, 4 journees, tout le monde joue chaque jour)
# ---------------------------------------------------------------------------
def _mk_match(day: str, home: str, away: str, hg: int, ag: int, season="2526"):
    row = {"Date": day, "Time": "20:00", "HomeTeam": home, "AwayTeam": away,
           "FTHG": str(hg), "FTAG": str(ag), "Div": "E0",
           "HS": "10", "AS": "8", "HST": "4", "AST": "3",
           "HC": "5", "AC": "4", "HY": "2", "AY": "1", "HR": "0", "AR": "0"}
    return parse_row_match(row, "E0", season, devigs=())


def _dataset():
    rows = [
        ("01/08/2025", "Alpha FC", "Beta FC", 2, 0),
        ("01/08/2025", "Gamma FC", "Delta FC", 1, 1),
        ("08/08/2025", "Alpha FC", "Gamma FC", 0, 1),
        ("08/08/2025", "Beta FC", "Delta FC", 2, 1),
        ("15/08/2025", "Alpha FC", "Delta FC", 1, 0),
        ("15/08/2025", "Beta FC", "Gamma FC", 0, 2),
        ("22/08/2025", "Gamma FC", "Beta FC", 1, 0),
        ("22/08/2025", "Delta FC", "Alpha FC", 1, 1),
    ]
    out = []
    for day, h, a, hg, ag in rows:
        rm = _mk_match(day, h, a, hg, ag)
        assert rm is not None
        out.append(rm)
    out.sort(key=lambda r: (r.day, r.div, r.home_norm, r.away_norm))
    return out


# ---------------------------------------------------------------------------
# walk-forward : aucune fuite du futur
# ---------------------------------------------------------------------------
def test_walkforward_probs_ignore_future_matches():
    ds = _dataset()
    cfg = make_cfg({})
    full = run_model_pass(ds, {"2526"}, 0.65, 0.0, cfg, elo_weight=0.4)
    # on coupe le dataset a la 2e journee : les records de la journee 2 doivent
    # etre STRICTEMENT identiques (meme profils, meme Elo, memes lambdas)
    cut = [rm for rm in ds if rm.day.isoformat() <= "2025-08-08"]
    trunc = run_model_pass(cut, {"2526"}, 0.65, 0.0, cfg, elo_weight=0.4)
    assert len(full) == 8 and len(trunc) == 4
    by_id_full = {rec.rm.match.match_id: rec for rec in full[:4]}
    for rec in trunc:
        base = by_id_full[rec.rm.match.match_id]
        assert rec.probs == base.probs
        assert rec.lambda_home == pytest.approx(base.lambda_home)
        assert rec.lambda_away == pytest.approx(base.lambda_away)
        assert rec.n_elo_home == base.n_elo_home
        assert rec.n_elo_away == base.n_elo_away


def test_elo_counters_start_at_zero_then_increment_after_the_day():
    ds = _dataset()
    recs = run_model_pass(ds, {"2526"}, 0.65, 0.0, make_cfg({}), elo_weight=0.4)
    by_day = {}
    for rec in recs:
        by_day.setdefault(rec.rm.day.isoformat(), []).append(rec)
    # jour 1 : personne n'a encore joue -> compteurs Elo a 0
    for rec in by_day["2025-08-01"]:
        assert rec.n_elo_home == 0 and rec.n_elo_away == 0
    # jour 2 : chaque equipe a 1 match joue (la journee 1, ajoutee apres evaluation)
    for rec in by_day["2025-08-08"]:
        assert rec.n_elo_home == 1 and rec.n_elo_away == 1
    for rec in by_day["2025-08-15"]:
        assert rec.n_elo_home == 2 and rec.n_elo_away == 2
    for rec in by_day["2025-08-22"]:
        assert rec.n_elo_home == 3 and rec.n_elo_away == 3


def test_elo_blend_only_when_both_teams_mature():
    ds = _dataset()
    cfg = make_cfg({})
    no_elo = run_model_pass(ds, {"2526"}, 0.65, 0.0, cfg, elo_weight=0.0)
    elo = run_model_pass(ds, {"2526"}, 0.65, 0.0, cfg, elo_weight=0.4,
                         elo_min_games=3)
    by_key = {rec.rm.match.match_id: rec for rec in no_elo}
    changed_days = {}
    for rec in elo:
        base = by_key[rec.rm.match.match_id]
        same = (rec.lambda_home == pytest.approx(base.lambda_home)
                and rec.lambda_away == pytest.approx(base.lambda_away))
        changed_days.setdefault(rec.rm.day.isoformat(), []).append(not same)
    # jours 1-2 (equipes non matures) : lambda inchanges
    for d in ("2025-08-01", "2025-08-08"):
        assert changed_days[d] == [False, False]
    # jour 4 : les deux equipes ont 3 matchs -> au moins un lambda bouge
    assert any(changed_days["2025-08-22"])


# ---------------------------------------------------------------------------
# metriques
# ---------------------------------------------------------------------------
def test_logloss_brier_reference_values():
    # prediction parfaite (bornee) : log-loss ~ 0, Brier 0
    ll, br, n = _logloss_brier([([1.0, 0.0, 0.0], 0)])
    assert n == 1 and ll == pytest.approx(0.0, abs=1e-6) and br == pytest.approx(0.0)
    # [0.5, 0.25, 0.25] sur l'issue 0 : -ln(0.5) et 0.25^2 + 2*0.25^2 = 0.375
    ll, br, n = _logloss_brier([([0.5, 0.25, 0.25], 0)])
    assert ll == pytest.approx(0.693147, abs=1e-5)
    assert br == pytest.approx(0.375)
    # liste vide -> (None, None, 0)
    assert _logloss_brier([]) == (None, None, 0)


# ---------------------------------------------------------------------------
# calibration bayesienne simulee (--calibrate) : memes regles que la prod
# ---------------------------------------------------------------------------
def test_walk_forward_calibrator_formula_and_min_n():
    c = WalkForwardCalibrator(alpha=12.0, min_n=4)
    # sous min_n, la probabilite est inchangee
    for _ in range(3):
        c.record(0.5, 0.0, "1X2")
    assert c.adjust(0.5, "1X2") == pytest.approx(0.5)
    c.record(0.5, 0.0, "1X2")   # n=4, hits=0
    # (hits + alpha*p) / (n + alpha) = (0 + 6) / 16
    assert c.adjust(0.5, "1X2") == pytest.approx(0.375)
    # un bucket non alimente reste intact (borne a 0.99)
    assert c.adjust(0.85, "1X2") == pytest.approx(0.85)
    assert c.adjust(0.995, "1X2") == pytest.approx(0.99)


def test_walk_forward_calibrator_market_fallback_to_global():
    c = WalkForwardCalibrator(alpha=12.0, min_n=4)
    for _ in range(4):
        c.record(0.5, 0.0)          # global bucket 5 : n=4, hits=0
    c.record(0.5, 1.0, "TOTAL")     # marche TOTAL : n=1 < 4, global -> n=5 hits=1
    # marche insuffisant -> repli sur le bucket global (n=5, hits=1)
    assert c.adjust(0.5, "TOTAL") == pytest.approx((1 + 12 * 0.5) / 17.0)
    for _ in range(3):
        c.record(0.5, 1.0, "TOTAL")  # TOTAL : n=4, hits=4 -> il prime
    assert c.adjust(0.5, "TOTAL") == pytest.approx((4 + 12 * 0.5) / 16.0)


def test_run_select_pass_wires_the_walk_forward_calibrator(monkeypatch):
    ds = _dataset()
    cfg = make_cfg({"min_history_matches": 0})
    records = run_model_pass(ds, {"2526"}, 0.65, 0.0, cfg, elo_weight=0.4)
    seen = []

    def fake_select_best(*args, **kwargs):
        seen.append(kwargs.get("calibrator"))
        return None, None

    monkeypatch.setattr("tools.backtest.select_best", fake_select_best)
    assert run_select_pass(records, cfg, 0.0, "power", calibrate=True) == []
    assert seen and all(c is not None for c in seen)
    seen.clear()
    assert run_select_pass(records, cfg, 0.0, "power") == []
    assert seen and all(c is None for c in seen)


def _dataset_with_quotes():
    """Meme calendrier que _dataset(), avec des cotes 1X2 reelles (B365) pour
    que best_quotes contienne des candidats a calibrer."""
    rows = [
        ("01/08/2025", "Alpha FC", "Beta FC", 2, 0),
        ("01/08/2025", "Gamma FC", "Delta FC", 1, 1),
        ("08/08/2025", "Alpha FC", "Gamma FC", 0, 1),
        ("08/08/2025", "Beta FC", "Delta FC", 2, 1),
        ("15/08/2025", "Alpha FC", "Delta FC", 1, 0),
        ("15/08/2025", "Beta FC", "Gamma FC", 0, 2),
        ("22/08/2025", "Gamma FC", "Beta FC", 1, 0),
        ("22/08/2025", "Delta FC", "Alpha FC", 1, 1),
    ]
    out = []
    for day, h, a, hg, ag in rows:
        row = {"Date": day, "Time": "20:00", "HomeTeam": h, "AwayTeam": a,
               "FTHG": str(hg), "FTAG": str(ag), "Div": "E0",
               "HS": "10", "AS": "8", "HST": "4", "AST": "3",
               "HC": "5", "AC": "4", "HY": "2", "AY": "1", "HR": "0", "AR": "0",
               "B365H": "2.10", "B365D": "3.40", "B365A": "3.60"}
        rm = parse_row_match(row, "E0", "2526", devigs=("power",))
        assert rm is not None and rm.best_quotes
        out.append(rm)
    out.sort(key=lambda r: (r.day, r.div, r.home_norm, r.away_norm))
    return out


def test_run_select_pass_calibrate_all_feeds_every_candidate(monkeypatch):
    ds = _dataset_with_quotes()
    cfg = make_cfg({"min_history_matches": 0})
    records = run_model_pass(ds, {"2526"}, 0.65, 0.0, cfg, elo_weight=0.4)
    counts = []

    def fake_select_best(*args, **kwargs):
        cal = kwargs.get("calibrator")
        counts.append(sum(v[0] for v in cal._global.values()) if cal else -1)
        return None, None

    monkeypatch.setattr("tools.backtest.select_best", fake_select_best)
    assert run_select_pass(records, cfg, 0.0, "power", calibrate=True,
                           calibrate_all=True) == []
    assert len(counts) == len(records) and counts[0] == 0
    # chaque match ajoute ses 3 candidats 1X2 (HOME/DRAW/AWAY)
    assert counts == [3 * i for i in range(len(records))]
    # calibrate_all implique a lui seul le calibrateur
    counts.clear()
    run_select_pass(records, cfg, 0.0, "power", calibrate_all=True)
    assert counts and all(c >= 0 for c in counts) and counts[-1] > 0
    # en mode picks, aucun candidat non choisi n'est enregistre (select_best
    # ne renvoyant rien, le calibrateur reste vide)
    counts.clear()
    run_select_pass(records, cfg, 0.0, "power", calibrate=True)
    assert counts and all(c == 0 for c in counts)


# ---------------------------------------------------------------------------
# temperature scaling de la matrice (--temps) : p' ~ p^(1/t)
# ---------------------------------------------------------------------------
def test_temp_cat_identity_and_flattening():
    assert _temp_cat([0.7, 0.2, 0.1], 1.0) == [0.7, 0.2, 0.1]
    flat = _temp_cat([0.7, 0.2, 0.1], 2.0)
    assert sum(flat) == pytest.approx(1.0)
    assert flat[0] < 0.7 and flat[1] > 0.2 and flat[2] > 0.1
    # t < 1 durcit
    sharp = _temp_cat([0.7, 0.2, 0.1], 0.5)
    assert sharp[0] > 0.7 and sharp[2] < 0.1


def test_temp_probs_covers_every_market():
    probs = {
        "1X2": {"HOME": 0.7, "DRAW": 0.2, "AWAY": 0.1},
        "BTTS": {"YES": 0.8, "NO": 0.2},
        "TOTAL": {2.5: {"OVER": 0.6, "UNDER": 0.35, "PUSH": 0.05}},
        "TEAM_TOTAL_HOME": {1.5: {"OVER": 0.55, "UNDER": 0.4, "PUSH": 0.05}},
        "AH": {-0.5: {"HOME": {"WIN": 0.6, "PUSH": 0.1},
                      "AWAY": {"WIN": 0.3, "PUSH": 0.1}}},
    }
    assert temp_probs(probs, 1.0) is probs
    out = temp_probs(probs, 2.0)
    p1 = out["1X2"]
    assert sum(p1.values()) == pytest.approx(1.0)
    assert p1["HOME"] < 0.7 and p1["AWAY"] > 0.1
    assert sum(out["BTTS"].values()) == pytest.approx(1.0)
    assert out["BTTS"]["YES"] < 0.8
    tot = out["TOTAL"][2.5]
    assert sum(tot.values()) == pytest.approx(1.0)
    assert tot["PUSH"] > 0.05 and tot["OVER"] < 0.6
    assert sum(out["TEAM_TOTAL_HOME"][1.5].values()) == pytest.approx(1.0)
    ah_home = out["AH"][-0.5]["HOME"]
    ah_away = out["AH"][-0.5]["AWAY"]
    assert ah_home["WIN"] + ah_home["PUSH"] <= 1.0 and ah_away["WIN"] + ah_away["PUSH"] <= 1.0
    # l'avantage HOME s'aplatit vers 0.5 quand T augmente
    assert ah_home["WIN"] < 0.6 and ah_home["WIN"] > ah_away["WIN"]
    # aplatir augmente la masse PUSH des deux cotes (1.1 -> ~1.19) et reduit
    # l'ecart HOME/AWAY
    assert (ah_home["WIN"] + ah_home["PUSH"] + ah_away["WIN"] + ah_away["PUSH"]) > 1.1
    assert ah_home["WIN"] - ah_away["WIN"] < 0.6 - 0.3


def test_run_select_pass_temperature_reaches_select_best(monkeypatch):
    ds = _dataset_with_quotes()
    cfg = make_cfg({"min_history_matches": 0})
    records = run_model_pass(ds, {"2526"}, 0.65, 0.0, cfg, elo_weight=0.4)
    seen = []

    def fake_select_best(*args, **kwargs):
        seen.append(dict(args[2].get("1X2")))
        return None, None

    monkeypatch.setattr("tools.backtest.select_best", fake_select_best)
    run_select_pass(records, cfg, 0.0, "power", temperature=1.0)
    base = list(seen)
    seen.clear()
    run_select_pass(records, cfg, 0.0, "power", temperature=2.0)
    flat = list(seen)
    assert base and len(base) == len(flat) == len(records)
    for b, f in zip(base, flat):
        assert sum(b.values()) == pytest.approx(1.0)
        assert sum(f.values()) == pytest.approx(1.0)
        # aplatissement : le max baisse et le min monte (quel que soit le favori)
        assert max(f.values()) <= max(b.values()) + 1e-12
        assert min(f.values()) >= min(b.values()) - 1e-12
        assert max(f.values()) - min(f.values()) <= max(b.values()) - min(b.values()) + 1e-12


def test_evaluate_1x2_temperature_changes_model_logloss():
    ds = _dataset()
    cfg = make_cfg({})
    records = run_model_pass(ds, {"2526"}, 0.65, 0.0, cfg, elo_weight=0.4)
    r1 = evaluate_1x2(records, 0.0, "power", 0, temperature=1.0)
    r2 = evaluate_1x2(records, 0.0, "power", 0, temperature=2.0)
    assert r1["logloss"]["model"] != pytest.approx(r2["logloss"]["model"])
    assert r2["logloss"]["model"] >= r1["logloss"]["model"] - 1e-12
