# -*- coding: utf-8 -*-
"""Moteur de buts : Poisson bivarie + correction Dixon-Coles, puis
probabilites de marche (1X2, O/U, BTTS, team totals, handicap asiatique)."""
import math
from typing import Dict, List, Tuple

MAX_GOALS = 10


def poisson_pmf(lam: float, k: int) -> float:
    return math.exp(-lam) * lam ** k / math.factorial(k)


def _tau(h: int, a: int, lh: float, la: float, rho: float) -> float:
    if h == 0 and a == 0:
        return max(0.0, 1.0 - lh * la * rho)
    if h == 0 and a == 1:
        return max(0.0, 1.0 + lh * rho)
    if h == 1 and a == 0:
        return max(0.0, 1.0 + la * rho)
    if h == 1 and a == 1:
        return max(0.0, 1.0 - rho)
    return 1.0


def build_score_matrix(lh: float, la: float, rho: float = -0.05,
                       max_goals: int = MAX_GOALS) -> List[List[float]]:
    """Matrice de score P(home=i, away=j), corrigee Dixon-Coles puis normalisee."""
    rho = max(-0.2, min(0.1, rho))
    m = [[0.0] * (max_goals + 1) for _ in range(max_goals + 1)]
    for h in range(max_goals + 1):
        ph = poisson_pmf(lh, h)
        for a in range(max_goals + 1):
            m[h][a] = ph * poisson_pmf(la, a) * _tau(h, a, lh, la, rho)
    s = sum(sum(r) for r in m)
    if s <= 0:
        raise ValueError("matrice de score nulle (lambdas invalides ?)")
    return [[v / s for v in row] for row in m]


def p_1x2(m: List[List[float]]) -> Dict[str, float]:
    ph = pa = pd = 0.0
    for h in range(len(m)):
        for a in range(len(m[0])):
            p = m[h][a]
            if h > a:
                ph += p
            elif h == a:
                pd += p
            else:
                pa += p
    return {"HOME": ph, "DRAW": pd, "AWAY": pa}


def p_btts(m: List[List[float]]) -> Dict[str, float]:
    yes = sum(m[h][a] for h in range(1, len(m)) for a in range(1, len(m[0])))
    return {"YES": yes, "NO": 1.0 - yes}


def split_quarter(line: float) -> List[Tuple[float, float]]:
    """Decoupe une ligne en sous-pairs (ligne, poids) :
    x.25 -> [(x-0.25? ) ...] ex 2.25 -> [(2.0, .5), (2.5, .5)] ;
    x.75 -> [(2.5, .5), (3.0, .5)] ; entier/half -> poids 1.0."""
    l = float(line)
    if abs(l - round(l)) < 1e-9 or abs(l * 2 - round(l * 2)) < 1e-9:
        return [(l, 1.0)]
    lower = math.floor(l) if (l % 1) == 0.75 else math.floor(l)
    # 2.25 -> 2.0/2.5 ; 2.75 -> 2.5/3.0
    if abs(l % 1 - 0.25) < 1e-9:
        return [(l - 0.25, 0.5), (l + 0.25, 0.5)]
    if abs(l % 1 - 0.75) < 1e-9:
        return [(l - 0.25, 0.5), (l + 0.25, 0.5)]
    return [(l, 1.0)]


def _total_over_push(m: List[List[float]], line: float) -> Tuple[float, float]:
    """P(total > line), P(total == line) pour une sous-ligne donnee."""
    over = push = 0.0
    for h in range(len(m)):
        for a in range(len(m[0])):
            t = h + a
            p = m[h][a]
            if t > line:
                over += p
            elif abs(t - line) < 1e-9:
                push += p
    return over, push


def p_total_outcome(m: List[List[float]], line: float) -> Dict[str, float]:
    """OVER/UNDER/PUSH pour ligne entiere/half/quart (push pondere 0.5 sur les quarts)."""
    parts = split_quarter(line)
    over = under = push = 0.0
    for sub, w in parts:
        o, pu = _total_over_push(m, sub)
        over += w * o
        push += w * pu
        under += w * (1.0 - o - pu)
    total = over + under + push
    return {"OVER": over / total, "UNDER": under / total, "PUSH": push / total}


def _margin_over(m: List[List[float]], adj: float) -> Tuple[float, float]:
    """Pour handicap asiatique : P(marge + adj > 0), P(== 0)."""
    win = push = 0.0
    for h in range(len(m)):
        for a in range(len(m[0])):
            d = (h - a) + adj
            p = m[h][a]
            if d > 1e-9:
                win += p
            elif abs(d) < 1e-9:
                push += p
    return win, push


def _margin_away(m: List[List[float]], line_away: float) -> Tuple[float, float]:
    """Pour l'equipe exterieure : P((away - home) + line_away > 0), P(== 0)."""
    win = push = 0.0
    for h in range(len(m)):
        for a in range(len(m[0])):
            d = (a - h) + line_away
            p = m[h][a]
            if d > 1e-9:
                win += p
            elif abs(d) < 1e-9:
                push += p
    return win, push


def p_ah_outcome(m: List[List[float]], line_home: float) -> Dict[str, Dict[str, float]]:
    """Probabilites de couverture du handicap (line_home = handicap du DOMICILE).
    Retourne {"HOME": {WIN, PUSH}, "AWAY": {WIN, PUSH}} (PUSH pondere 0.5 sur quarts)."""
    parts = split_quarter(line_home)
    hw = hp = 0.0
    for sub, w in parts:
        w_, pu = _margin_over(m, sub)
        hw += w * w_
        hp += w * pu
    aq = split_quarter(-line_home)
    aw = ap = 0.0
    for sub, w in aq:
        w_, pu = _margin_away(m, sub)
        aw += w * w_
        ap += w * pu
    return {"HOME": {"WIN": hw, "PUSH": hp}, "AWAY": {"WIN": aw, "PUSH": ap}}


def p_team_total(m: List[List[float]], side: str, line: float) -> Dict[str, float]:
    idx = 0 if side == "HOME" else 1
    parts = split_quarter(line)
    over = push = under = 0.0
    for sub, w in parts:
        o = pu = 0.0
        for h in range(len(m)):
            for a in range(len(m[0])):
                v = (h if idx == 0 else a)
                if v > sub:
                    o += m[h][a]
                elif abs(v - sub) < 1e-9:
                    pu += m[h][a]
        over += w * o
        push += w * pu
        under += w * (1 - o - pu)
    t = over + under + push
    return {"OVER": over / t, "UNDER": under / t, "PUSH": push / t}


def market_probs_from_matrix(m: List[List[float]],
                             total_lines=(1.5, 2.5, 3.5),
                             ah_lines=(-2.0, -1.5, -1.0, -0.75, -0.5, -0.25, 0.0,
                                       0.25, 0.5, 0.75, 1.0, 1.5, 2.0),
                             team_total_lines=(0.5, 1.5, 2.5, 3.5)) -> Dict:
    out = {
        "1X2": p_1x2(m),
        "BTTS": p_btts(m),
        "TOTAL": {ln: p_total_outcome(m, ln) for ln in total_lines},
        "TEAM_TOTAL_HOME": {ln: p_team_total(m, "HOME", ln) for ln in team_total_lines},
        "TEAM_TOTAL_AWAY": {ln: p_team_total(m, "AWAY", ln) for ln in team_total_lines},
        "AH": {ln: p_ah_outcome(m, ln) for ln in ah_lines},
    }
    return out
