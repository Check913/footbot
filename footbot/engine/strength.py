# -*- coding: utf-8 -*-
"""Profil de force d'equipe : attaque/defense/corners/cartons/tirs,
retrécis bayesien vers la moyenne de ligue, splits domicile/exterieur si
l'echantillon le permet, xG melange aux buts reels."""
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional

from ..models import MatchStats


@dataclass
class TeamProfile:
    name: str
    n: int = 0
    # buts (efficacite blendee xG)
    att_home: float = 1.0
    def_home: float = 1.0
    att_away: float = 1.0
    def_away: float = 1.0
    att: float = 1.0
    dfn: float = 1.0
    # props (valeurs absolues par match)
    corners_for: float = 5.0
    corners_against: float = 5.0
    shots_for: float = 12.0
    shots_against: float = 12.0
    sot_for: float = 4.5
    sot_against: float = 4.5
    yellows: float = 2.0
    reds: float = 0.1
    # meta
    has_venue_split: bool = False
    last_match_date: Optional[date] = None
    recent_form: List[str] = field(default_factory=list)   # ["W","D","L",...] recent -> ancien


def _blend(xg, goals, xg_weight: float) -> float:
    # xG = 0.0 est une MESURE (match sans occasion), pas une donnee absente :
    # seul None signifie "xG inconnu" (l'ancien test xg > 0 l'effacait).
    if xg is not None:
        return xg_weight * xg + (1 - xg_weight) * goals
    return goals


def _shrink(total: float, n: int, mu: float, k: int) -> float:
    """Moyenne retiree vers mu avec poids a priori k matchs."""
    if n <= 0:
        return mu
    return (total + k * mu) / (n + k)


def _result(s: MatchStats) -> str:
    if s.goals_for > s.goals_against:
        return "W"
    if s.goals_for == s.goals_against:
        return "D"
    return "L"


def build_profiles(histories: Dict[str, List[MatchStats]], league_of: Dict[str, str],
                   xg_weight: float = 0.65, shrink_k: int = 6,
                   min_venue_split: int = 5,
                   half_life_days: float = 0.0) -> Dict[str, TeamProfile]:
    """Construit les profils + moyennes de ligue a partir de TOUT l'historique fourni.

    histories : norm_equipe -> liste de MatchStats (recents d'abord ou non, peu importe)
    league_of : norm_equipe -> code de ligue utilise pour les moyennes de reference
    half_life_days : décroissance temporelle des stats d'équipe (0 = poids égaux
    à tous les matchs, comportement historique ; 180-240 recommandé pour que
    la forme récente pèse davantage que les matchs d'il y a 6 mois).
    """
    half_life = float(half_life_days or 0.0)
    # Moyennes de ligue (par code)
    lg_goals_team: Dict[str, List[float]] = {}
    lg_goals_home: Dict[str, List[float]] = {}
    lg_goals_away: Dict[str, List[float]] = {}
    lg_corners_team: Dict[str, List[float]] = {}
    lg_shots_team: Dict[str, List[float]] = {}
    lg_sot_team: Dict[str, List[float]] = {}
    lg_cards_team: Dict[str, List[float]] = {}
    for team, rows in histories.items():
        lg = league_of.get(team, "GEN")
        for s in rows:
            g = _blend(s.xg_for, s.goals_for, xg_weight)
            ga = _blend(s.xg_against, s.goals_against, xg_weight)
            lg_goals_team.setdefault(lg, []).extend([g, ga])
            (lg_goals_home if s.is_home else lg_goals_away).setdefault(lg, []).append(g)
            if s.corners_for is not None:
                lg_corners_team.setdefault(lg, []).extend([s.corners_for, s.corners_against or s.corners_for])
            if s.shots_for is not None:
                lg_shots_team.setdefault(lg, []).extend([s.shots_for, s.shots_against or s.shots_for])
            if s.sot_for is not None:
                lg_sot_team.setdefault(lg, []).extend([s.sot_for, s.sot_against or s.sot_for])
            if s.yellows is not None:
                lg_cards_team.setdefault(lg, []).extend([s.yellows, s.opp_yellows or s.yellows])
    lgmu = {
        "goals_team": {lg: (sum(v) / len(v)) for lg, v in lg_goals_team.items() if v},
        "goals_home": {lg: (sum(v) / len(v)) for lg, v in lg_goals_home.items() if v},
        "goals_away": {lg: (sum(v) / len(v)) for lg, v in lg_goals_away.items() if v},
        "corners": {lg: (sum(v) / len(v)) for lg, v in lg_corners_team.items() if v},
        "shots": {lg: (sum(v) / len(v)) for lg, v in lg_shots_team.items() if v},
        "sot": {lg: (sum(v) / len(v)) for lg, v in lg_sot_team.items() if v},
        "cards": {lg: (sum(v) / len(v)) for lg, v in lg_cards_team.items() if v},
    }
    GLOB = {"goals_team": 1.35, "goals_home": 1.5, "goals_away": 1.2,
            "corners": 5.0, "shots": 11.5, "sot": 4.2, "cards": 2.2}

    def mu(kind: str, lg: str) -> float:
        v = lgmu[kind].get(lg)
        if v is None or v <= 0:
            v = lgmu[kind].get("GEN") or GLOB[kind]
        return v if v > 0 else GLOB[kind]

    profiles: Dict[str, TeamProfile] = {}
    for team, rows in histories.items():
        rows = sorted(rows, key=lambda s: s.date, reverse=True)[:25]
        p = TeamProfile(name=team, n=len(rows))
        if not rows:
            profiles[team] = p
            continue
        lg = league_of.get(team, "GEN")
        mg, ma = mu("goals_team", lg), mu("goals_team", lg)
        mh, mav = mu("goals_home", lg), mu("goals_away", lg)
        home_rows = [s for s in rows if s.is_home]
        away_rows = [s for s in rows if not s.is_home]
        try:
            ref_day = date.fromisoformat(rows[0].date)
        except Exception:
            ref_day = None

        def w_of(s) -> float:
            if half_life <= 0 or ref_day is None:
                return 1.0
            try:
                age = (ref_day - date.fromisoformat(s.date)).days
            except Exception:
                return 1.0
            return 0.5 ** (max(0, age) / half_life)

        def sums(rs):
            # sommes pondérées : n_eff = somme des poids (n matchs si half_life=0)
            g_for = g_ag = n_eff = 0.0
            for s in rs:
                w = w_of(s)
                g_for += w * _blend(s.xg_for, s.goals_for, xg_weight)
                g_ag += w * _blend(s.xg_against, s.goals_against, xg_weight)
                n_eff += w
            return g_for, g_ag, n_eff

        gf_h, ga_h, n_h = sums(home_rows)
        gf_a, ga_a, n_a = sums(away_rows)
        p.has_venue_split = (len(home_rows) >= min_venue_split
                             and len(away_rows) >= min_venue_split)
        p.att_home = _shrink(gf_h, n_h, mh, shrink_k) / mh
        p.def_home = _shrink(ga_h, n_h, mh, shrink_k) / mh
        p.att_away = _shrink(gf_a, n_a, mav, shrink_k) / mav
        p.def_away = _shrink(ga_a, n_a, mav, shrink_k) / mav
        gf_all, ga_all, n_all = sums(rows)
        p.att = _shrink(gf_all, n_all, mg, shrink_k) / mg
        p.dfn = _shrink(ga_all, n_all, ma, shrink_k) / ma

        def abs_avg(getter, fallback):
            num = den = 0.0
            for s in rows:
                v = getter(s)
                if v is None:
                    continue
                w = w_of(s)
                num += w * v
                den += w
            return (num / den) if den > 0 else fallback

        p.corners_for = abs_avg(lambda s: s.corners_for, mu("corners", lg))
        p.corners_against = abs_avg(lambda s: s.corners_against, mu("corners", lg))
        p.shots_for = abs_avg(lambda s: s.shots_for, mu("shots", lg))
        p.shots_against = abs_avg(lambda s: s.shots_against, mu("shots", lg))
        p.sot_for = abs_avg(lambda s: s.sot_for, mu("sot", lg))
        p.sot_against = abs_avg(lambda s: s.sot_against, mu("sot", lg))
        p.yellows = abs_avg(lambda s: s.yellows, mu("cards", lg))
        p.reds = abs_avg(lambda s: s.reds, 0.10)
        p.recent_form = [_result(s) for s in rows[:6]]
        try:
            p.last_match_date = date.fromisoformat(rows[0].date)
        except Exception:
            p.last_match_date = None
        profiles[team] = p
    return profiles
