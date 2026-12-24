# -*- coding: utf-8 -*-
"""Ancrage au marché : de-vigmentation des cotes et consensus multi-bookmakers.

Trois méthodes de retrait de la marge (« vig ») :
- proportionnelle : p_i = (1/o_i) / somme(1/o_j) — simple, suppose une marge
  repartie uniformément (biaise favori/outsider) ;
- puissance (power) : p_i = (1/o_i)^k avec k résolu pour somme(p_i)=1 — corrige
  une partie du biais favori-outsider ;
- Shin (1992) : modèle d'initié z résolu par recherche du premier zéro de
  somme(p_i(z)) = 1 — référence académique pour le biais favori-outsider.

Le consensus est la moyenne des probabilités fair par bookmaker (chaque book
dé-vigué séparément), restreinte aux books complets (toutes les issues).
Les pseudos-books « Max »/« Avg » et les cotes de clôture sont exclus : ils ne
représentent pas un prix réellement jouable.
"""
import math
from collections import defaultdict
from typing import Dict, Iterable, Optional

# issues requises par marché pour qu'un book soit considéré complet
OUTCOMES = {
    "1X2": ("HOME", "DRAW", "AWAY"),
    "TOTAL": ("OVER", "UNDER"),
    "AH": ("HOME", "AWAY"),
    "BTTS": ("YES", "NO"),
    "TEAM_TOTAL_HOME": ("OVER", "UNDER"),
    "TEAM_TOTAL_AWAY": ("OVER", "UNDER"),
    "CORNERS": ("OVER", "UNDER"),
    "CARDS_Y": ("OVER", "UNDER"),
    "SHOTS": ("OVER", "UNDER"),
    "SHOTS_OT": ("OVER", "UNDER"),
}

_PSEUDO_BOOKS = ("max", "avg", "average", "marathon")


def _implied(odds: Dict[str, float]) -> Optional[Dict[str, float]]:
    """Probabilités implicites 1/o pour des cotes décimales valides (> 1)."""
    out: Dict[str, float] = {}
    for k, o in (odds or {}).items():
        try:
            v = float(o)
        except (TypeError, ValueError):
            continue
        if v > 1.0:
            out[k] = 1.0 / v
    if len(out) < 2:
        return None
    return out


def _norm(probs: Dict[str, float]) -> Dict[str, float]:
    s = sum(probs.values())
    if s <= 0:
        return dict(probs)
    return {k: v / s for k, v in probs.items()}


def devig_proportional(odds: Dict[str, float]) -> Optional[Dict[str, float]]:
    inv = _implied(odds)
    if not inv:
        return None
    return _norm(inv)


def devig_power(odds: Dict[str, float]) -> Optional[Dict[str, float]]:
    """p_i = (1/o_i)^k, k résolu par dichotomie pour somme(p_i) = 1.
    Sans marge (somme des implicites <= 1), retombe sur le proportionnel."""
    inv = _implied(odds)
    if not inv:
        return None
    s = sum(inv.values())
    if s <= 1.0:
        return _norm(inv)
    lo, hi = 1.0, 6.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if sum(v ** mid for v in inv.values()) > 1.0:
            lo = mid
        else:
            hi = mid
    k = 0.5 * (lo + hi)
    return _norm({key: v ** k for key, v in inv.items()})


def _shin_probs(inv: Dict[str, float], s: float, z: float) -> Dict[str, float]:
    """p_i(z) de Shin avec q_i = 1/o_i et s = somme(q)."""
    if z >= 1.0:
        z = 0.999999
    out = {}
    for key, q in inv.items():
        out[key] = (math.sqrt(z * z + 4.0 * (1.0 - z) * q * q / s) - z) / (2.0 * (1.0 - z))
    return out


def devig_shin(odds: Dict[str, float]) -> Optional[Dict[str, float]]:
    """Méthode de Shin (1992) : trouve le plus petit z in [0, 0.5] tel que
    somme(p_i(z)) <= 1 (la fonction part de sqrt(s) > 1 en z=0 et décroît
    d'abord ; on ne retient pas l'éventuelle seconde racine)."""
    inv = _implied(odds)
    if not inv:
        return None
    s = sum(inv.values())
    if s <= 1.0:
        return _norm(inv)

    def total(z: float) -> float:
        return sum(_shin_probs(inv, s, z).values())

    prev = 0.0
    f_prev = total(prev)
    if f_prev <= 1.0:
        return _norm(_shin_probs(inv, s, 0.0))
    z_hit = None
    steps = 100
    for i in range(1, steps + 1):
        z = 0.5 * i / steps
        f = total(z)
        if f <= 1.0:
            lo, hi = prev, z
            for _ in range(60):
                mid = 0.5 * (lo + hi)
                if total(mid) > 1.0:
                    lo = mid
                else:
                    hi = mid
            z_hit = 0.5 * (lo + hi)
            break
        prev, f_prev = z, f
    if z_hit is None:  # pas de croisement : marge trop faible ou modèle dégénéré
        return devig_proportional(odds)
    return _norm(_shin_probs(inv, s, z_hit))


def devig(odds: Dict[str, float], method: str = "power") -> Optional[Dict[str, float]]:
    """Retire la marge selon la méthode demandée ('proportional'|'power'|'shin')."""
    m = (method or "power").lower()
    if m == "proportional":
        return devig_proportional(odds)
    if m == "shin":
        return devig_shin(odds)
    return devig_power(odds)


def canonical_line(market_key: str, line, outcome: str):
    """Ligne canonique pour l'agrégation : le handicap asiatique est stocké par
    équipe (la cote AWAY porte le handicap de l'équipe extérieure) ; on
    normalise sur la perspective DOMICILE pour comparer les books entre eux."""
    if line is None:
        return None
    try:
        v = float(line)
    except (TypeError, ValueError):
        return None
    if market_key == "AH" and outcome == "AWAY":
        v = -v
    return round(v, 2)


def is_ignored_book(name: str) -> bool:
    """Vrai pour un prix NON jouable : pseudo-book agrege (Max/Avg/Marathon),
    cote de cloture ((cloture)/(closing)), ou bookmaker vide. Ces lignes ne
    doivent jamais servir de cote de reference (EV, drift, meilleure cote)."""
    n = (name or "").strip().lower()
    if not n:
        return True
    if "cloture" in n or "closing" in n or "clôture" in n:
        return True
    base = n.split(" ")[0].split("(")[0]
    return base in _PSEUDO_BOOKS


def consensus_from_quotes(quotes: Iterable[dict], method: str = "power",
                          min_books: int = 1) -> Dict[tuple, float]:
    """Consensus fair-prob multi-books.

    quotes : itérables de dicts {market_key, line, outcome, decimal_odds, bookmaker}
    (sortie de db.all_quotes). Retourne {(market_key, ligne_canonique, outcome): p}
    où p est la probabilité dé-viguée moyenne des bookmakers complets."""
    books = defaultdict(lambda: defaultdict(dict))  # (mkey, cline) -> book -> outcome -> odds
    for q in quotes or []:
        mkey = q.get("market_key")
        outcome = q.get("outcome")
        if not mkey or not outcome or mkey not in OUTCOMES:
            continue
        books_key = q.get("bookmaker") or "?"
        if is_ignored_book(books_key):
            continue
        try:
            odds = float(q.get("decimal_odds") or 0)
        except (TypeError, ValueError):
            continue
        if odds <= 1.0:
            continue
        cl = canonical_line(mkey, q.get("line"), outcome)
        books[(mkey, cl)][str(books_key)][outcome] = odds

    out: Dict[tuple, float] = {}
    for (mkey, cl), per_book in books.items():
        need = OUTCOMES.get(mkey, ())
        acc: Dict[str, list] = defaultdict(list)
        for _book, odds_by in per_book.items():
            if any(o not in odds_by for o in need):
                continue  # book incomplet : ignoré pour ce marché
            fair = devig(odds_by, method)
            if not fair:
                continue
            for o in need:
                acc[o].append(fair[o])
        if not acc:
            continue
        if min(len(acc.get(o, [])) for o in need) < max(1, int(min_books)):
            continue
        avg = {o: sum(acc[o]) / len(acc[o]) for o in need}
        s = sum(avg.values())
        if s <= 0:
            continue
        for o, p in avg.items():
            out[(mkey, cl, o)] = p / s
    return out


def anchor_prob(p: float, q: Optional[float], weight: float) -> float:
    """Shrinkage de p vers la probabilité fair du marché q, en log-odds :
    logit(p') = (1-w) logit(p) + w logit(q). weight=0 -> p inchangée."""
    try:
        p = float(p)
        if q is None or weight <= 0:
            return p
        p = min(0.999, max(0.001, p))
        q = min(0.999, max(0.001, float(q)))
        lp = math.log(p / (1.0 - p))
        lq = math.log(q / (1.0 - q))
        z = (1.0 - float(weight)) * lp + float(weight) * lq
        return 1.0 / (1.0 + math.exp(-z))
    except (TypeError, ValueError, OverflowError):
        return p
