# -*- coding: utf-8 -*-
"""Audit anti-hallucination d'une recommandation : recalcul independant AVANT publication.

Chaque recommandation produite par le selecteur est re-verifiee a partir des
seules donnees de base (probabilite modele, cote, mise, confiance) avant
d'etre enregistree ou envoyee :

1. les valeurs sont finies (pas de NaN/inf) et dans leurs domaines ;
2. EV et edge sont RECALCULES (EV = p*o - 1 ; edge = p - 1/o) et compares a
   ceux affiches par la reco (tolerance d'arrondi 0.01) ;
3. bornes de plausibilite : edge <= analysis.max_edge_plausible,
   model_prob <= analysis.max_prob_plausible (un modele qui pretend 19%+
   d'avantage sur un marche liquide est presque toujours biaise) ;
4. cote >= 1.15, bookmaker renseigne (sans bookmaker la cote n'est pas
   tracable), confiance dans [0,1], mise dans [0, max_stake_units].

Toute anomalie -> liste non vide -> la recommandation est REJETEE (aucune
publication, aucun pari, compteur `rejected_audit`, raison dans le NO-BET).
"""
from typing import List

TOL = 0.01          # tolerance d'arrondi EV/edge
MIN_ODDS = 1.15

KNOWN_MARKETS = {"1X2", "TOTAL", "AH", "BTTS", "CORNERS",
                 "TEAM_TOTAL_HOME", "TEAM_TOTAL_AWAY"}


def _finite(x) -> bool:
    try:
        f = float(x)
    except (TypeError, ValueError):
        return False
    return f == f and abs(f) != float("inf")


def recompute(rec) -> tuple:
    """(ev, edge) recalcules a partir de (model_prob, odds)."""
    p, o = float(rec.model_prob), float(rec.odds)
    return p * o - 1.0, p - 1.0 / o


def audit_recommendation(rec, cfg) -> List[str]:
    """Liste des anomalies bloquantes (vide = recommandation conforme)."""
    issues: List[str] = []
    p = getattr(rec, "model_prob", None)
    o = getattr(rec, "odds", None)
    if not _finite(p) or not _finite(o):
        return ["valeurs non finies (probabilite/cote)"]
    p, o = float(p), float(o)

    if o < MIN_ODDS:
        issues.append("cote %.2f < %.2f" % (o, MIN_ODDS))
    if not (0.0 < p < 1.0):
        issues.append("probabilite %.4f hors (0,1)" % p)
    if not (getattr(rec, "market_key", None) in KNOWN_MARKETS):
        issues.append("marche inconnu %r" % (getattr(rec, "market_key", None),))

    max_edge = float(cfg.get("analysis.max_edge_plausible", 0.20))
    max_prob = float(cfg.get("analysis.max_prob_plausible", 0.85))
    if 0.0 < p <= 1.0:
        if p > max_prob + 1e-9:
            issues.append("proba modele %.1f%% > borne %.0f%%" % (p * 100, max_prob * 100))
    edge_calc, ev_calc = p - 1.0 / o, p * o - 1.0

    ev_shown = getattr(rec, "ev", None)
    edge_shown = getattr(rec, "edge", None)
    if not _finite(ev_shown) or abs(float(ev_shown) - ev_calc) > TOL:
        issues.append("EV affichee %s != recalcul %.3f" % (ev_shown, ev_calc))
    if not _finite(edge_shown) or abs(float(edge_shown) - edge_calc) > TOL:
        issues.append("edge affiche %s != recalcul %.3f" % (edge_shown, edge_calc))
    if edge_calc > max_edge + 1e-9:
        issues.append("edge recalcule %.1f%% > borne %.0f%%" % (edge_calc * 100, max_edge * 100))

    conf = getattr(rec, "confidence", None)
    if not _finite(conf) or not (0.0 <= float(conf) <= 1.0):
        issues.append("confiance hors [0,1] : %r" % (conf,))

    max_stake = float(cfg.get("analysis.max_stake_units", 2.0))
    stake = getattr(rec, "stake_units", None)
    if not _finite(stake) or float(stake) < 0.0 or float(stake) > max_stake + 1e-9:
        issues.append("mise hors [0, %.2f] : %r" % (max_stake, stake))

    if not str(getattr(rec, "bookmaker", "") or "").strip():
        issues.append("bookmaker absent (cote non tracable)")
    line = getattr(rec, "line", None)
    if line is not None and not _finite(line):
        issues.append("ligne non numerique : %r" % (line,))
    return issues
