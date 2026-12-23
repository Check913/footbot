# -*- coding: utf-8 -*-
"""Elo interne, calcule depuis NOTRE propre historique (aucune dependance externe).

Objectif : comparabilite INTER-LIGUES. Les profils att/def du moteur sont des
moyennes relatives a chaque championnat ; en coupe d'Europe, un leader grec n'a
rien a voir avec un leader belge. L'Elo apprend sur TOUS les matchs ingeres
(championnats + resultats UEFA qui relient les ligues) et sert de second avis :
les lambdas finaux sont un blend profils-ligue / Elo (poids configurable).
"""
import json
from typing import Dict, Tuple


def _gd_factor(gd: int) -> float:
    """Multiplicateur de K selon l'ecart de buts (0.75 a 1.75)."""
    if gd >= 3:
        return 1.75
    if gd == 2:
        return 1.5
    return 1.0


def _adapt_k(n_games: int) -> float:
    """K adaptatif : plus grand pour les equipes a faible historique.

    Un promu / un club inconnu demarre a 1500 et doit converger vite ; un club
    installe a un Elo deja stable et bouger moins evite le bruit."""
    if n_games < 5:
        return 1.5
    if n_games < 12:
        return 1.25
    return 1.0


def compute_elos(db, k: float = 24.0, base: float = 1500.0, hfa: float = 65.0,
                 max_rows: int = 40000,
                 adaptive: bool = True) -> Dict[str, Tuple[float, int]]:
    """Elo de chaque equipe : dict norm_equipe -> (elo, n_matchs_utilises).

    Source : table team_stats (chaque ligne = le point de vue d'une equipe sur un
    match joue) + table outcomes (matchs decouverts puis termines). Les paires
    sont dedupliquees ; les matchs futurs (eventuels) sont ignores.
    adaptive : K croissant pour les equipes a faible historique (zero-sum
    preserve : les deux equipes du match partagent le meme K effectif).
    """
    rows = db.query(
        "SELECT team_norm, date, opponent_norm, is_home, payload FROM team_stats "
        "ORDER BY date ASC LIMIT ?", (max_rows,))
    matches: Dict[Tuple[str, str, str], Tuple[str, float, float]] = {}
    for r in rows:
        try:
            d = json.loads(r["payload"] or "{}")
            gf, ga = d.get("goals_for"), d.get("goals_against")
            if gf is None or ga is None:
                continue
            home = r["team_norm"] if r["is_home"] else r["opponent_norm"]
            away = r["opponent_norm"] if r["is_home"] else r["team_norm"]
            if not home or not away:
                continue
            hg, ag = (gf, ga) if r["is_home"] else (ga, gf)
            matches[(r["date"], home, away)] = (r["date"], float(hg), float(ag))
        except Exception:
            continue
    for o in db.query(
            "SELECT m.home_norm AS h, m.away_norm AS a, m.kickoff_utc AS ko, "
            "o.home_goals AS hg, o.away_goals AS ag FROM outcomes o "
            "JOIN matches m ON m.match_id = o.match_id"):
        try:
            day = (o["ko"] or "")[:10]
            if o["hg"] is None or o["ag"] is None:
                continue
            matches[(day, o["h"], o["a"])] = (day, float(o["hg"]), float(o["ag"]))
        except Exception:
            continue

    today = __import__("datetime").date.today().isoformat()
    elos: Dict[str, float] = {}
    played: Dict[str, int] = {}
    for (key, val) in sorted(matches.items(), key=lambda kv: kv[1][0]):
        _d, home, away = key
        if _d > today:  # jamais de match futur dans l'entrainement
            continue
        eh = elos.get(home, base)
        ea = elos.get(away, base)
        expect_h = 1.0 / (1.0 + 10.0 ** ((ea - (eh + hfa)) / 400.0))
        hg, ag = val[1], val[2]
        if hg > ag:
            actual = 1.0
        elif hg == ag:
            actual = 0.5
        else:
            actual = 0.0
        k_eff = k
        if adaptive:
            k_eff = k * max(_adapt_k(played.get(home, 0)), _adapt_k(played.get(away, 0)))
        delta = k_eff * _gd_factor(int(abs(hg - ag))) * (actual - expect_h)
        elos[home] = eh + delta
        elos[away] = ea - delta
        played[home] = played.get(home, 0) + 1
        played[away] = played.get(away, 0) + 1
    return {t: (round(e, 1), played.get(t, 0)) for t, e in elos.items()}


def store_elos(db, elos: Dict[str, Tuple[float, int]]) -> None:
    db.kv_set("internal_elos", {
        "computed_at": __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc).isoformat(),
        "n_teams": len(elos),
        "elos": {t: v for t, (v, _n) in ((t, e) for t, e in elos.items())},
        "n_games": {t: n for t, (_v, n) in elos.items()},
    })


def load_elos(db) -> Dict[str, float]:
    d = db.kv_get("internal_elos") or {}
    return dict(d.get("elos") or {})


def supremacy(elo_home: float, elo_away: float, hfa: float = 65.0,
              scale: float = 260.0, cap: float = 2.0) -> float:
    """Différence de buts attendue (dom - ext) derivee de l'ecart Elo."""
    s = (elo_home - elo_away + hfa) / scale
    return max(-cap, min(cap, s))
