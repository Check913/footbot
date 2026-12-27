# -*- coding: utf-8 -*-
"""Suivi de performance des recommandations reglees (ROI, reussite, CLV).

Mesure ce que le bot a REELLEMENT emis : ce n'est pas une preuve d'edge.
Regles de reglement identiques au pipeline : hit 1.0 gagne, 0.5 push,
0.0 perdu ; quart de ligne = moyenne des sous-lignes (0.25/0.75).
"""
from typing import Dict, Iterable, List, Optional


def profit_units(hit: float, odds: float) -> float:
    """Profit en unites (mise = 1u) pour un hit et une cote decimale donnes.

    hit=1 -> +(odds-1) ; hit=0 -> -1 ; push (0.5) -> 0 ; quart 0.75/0.25 ->
    demi-gain / demi-perte. La formule h*(odds-1)-(1-h) est fausse pour un
    push (0.5), d'ou le cas explicite.
    """
    h = float(hit)
    if abs(h - 0.5) < 1e-9:
        return 0.0
    return h * (float(odds) - 1.0) - (1.0 - h)


def _agg(rows: List[Dict]) -> Dict[str, Optional[float]]:
    n = len(rows)
    if not n:
        return {"n": 0, "profit": 0.0, "roi": None, "hit": None,
                "pred": None, "brier": None, "clv_n": 0, "clv": None}
    profit = sum(float(r.get("profit") or 0.0) for r in rows)
    hits = sum(float(r.get("hit") or 0.0) for r in rows)
    preds = [float(r["model_prob"]) for r in rows if r.get("model_prob") is not None]
    briers = [(float(r["model_prob"]) - float(r["hit"])) ** 2 for r in rows
              if r.get("model_prob") is not None]
    clvs = [float(r["clv"]) for r in rows if r.get("clv") is not None]
    return {
        "n": n,
        "profit": profit,
        "roi": profit / n,
        "hit": hits / n,
        "pred": (sum(preds) / len(preds)) if preds else None,
        "brier": (sum(briers) / len(briers)) if briers else None,
        "clv_n": len(clvs),
        "clv": (sum(clvs) / len(clvs)) if clvs else None,
    }


def summarize(rows: Iterable[Dict]) -> Dict[str, object]:
    """Agrege les recos reglees : toutes, poussees Telegram, par marche."""
    rows = list(rows)
    sent = [r for r in rows if int(r.get("sent") or 0)]
    by_market: Dict[str, Dict] = {}
    for mk in sorted({str(r.get("market_key") or "") for r in rows}):
        if not mk:
            continue
        by_market[mk] = _agg([r for r in rows if str(r.get("market_key")) == mk])
    return {"all": _agg(rows), "sent": _agg(sent), "by_market": by_market}
