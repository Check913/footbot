# -*- coding: utf-8 -*-
"""Combiné « sûr » à cote cible (>= 10) : sélection sous gates stricts.

Objectif : proposer UN combiné par jour, coté au moins `combo.min_odds`
(10 par defaut), construit uniquement avec des recommandations que la
conscience a CONFIRMEES (badge VALUE FORTE par defaut) et qui passent des
seuils de qualite. Si aucune combinaison ne respecte TOUS les seuils, le
module refuse : aucun combiné n'est fabrique ni envoye (pas de pari force).

Gates par jambe (config `combo.*`) :
- verdict de conscience == CONFIRM (et `strong` si require_strong) ;
- min_leg_ev <= ev, min_leg_edge <= edge <= max_leg_edge ;
- confidence >= min_leg_confidence ;
- min_leg_prob <= p <= max_leg_prob ;
- min_leg_odds <= cote <= max_leg_odds ;
- kickoff dans [now + min_kickoff_hours, now + window_hours] ;
- un seul pick par match (matchs distincts dans le combiné).

Gates du combiné :
- 2..max_legs jambes ; cote = produit des cotes >= min_odds (et <= max_odds) ;
- probabilite conjointe = produit des p >= min_prob ;
- EV conjointe = produit(1 + ev_i) - 1 >= min_ev ;
- parmi les combinés admissibles : probabilite conjointe MAXIMALE
  (le plus « sûr » sous contrainte de cote).

Mise : Kelly fractionne (combo.kelly_fraction, plafonne par combo.max_stake_units).
Aucune garantie de gain : un combiné cote >= 10 reste a forte variance.
"""
import itertools
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from ..models import utcnow


@dataclass
class ComboLeg:
    match_id: str
    match_label: str
    league: str
    kickoff_utc: Optional[datetime]
    market_key: str
    selection: str
    odds: float
    model_prob: float
    ev: float
    edge: float
    confidence: float
    value_score: float = 0.0
    bookmaker: str = ""
    strong: bool = False
    verdict: str = ""


@dataclass
class Combo:
    legs: List[ComboLeg]
    odds: float
    model_prob: float
    ev: float
    edge: float
    stake_units: float
    created_at: datetime = field(default_factory=utcnow)


def _f(cfg, key: str, default: float) -> float:
    try:
        v = cfg.get("combo." + key, default)
        return float(default if v is None else v)
    except (TypeError, ValueError):
        return float(default)


def _i(cfg, key: str, default: int) -> int:
    try:
        v = cfg.get("combo." + key, default)
        return int(default if v is None else v)
    except (TypeError, ValueError):
        return int(default)


def combo_metrics(legs: List[ComboLeg]):
    """(cote, probabilite, EV, edge) d'un combiné de jambes independantes."""
    odds, prob, growth = 1.0, 1.0, 1.0
    for l in legs:
        odds *= float(l.odds)
        prob *= float(l.model_prob)
        growth *= (1.0 + float(l.ev))
    ev = growth - 1.0
    edge = prob - (1.0 / odds if odds > 0 else 0.0)
    return odds, prob, ev, edge


def leg_from_rec(rec) -> ComboLeg:
    """Recommendation (modele) -> jambe de combiné."""
    consc = getattr(rec, "conscience", None) or {}
    ko = getattr(rec, "kickoff_utc", None)
    if isinstance(ko, str):
        try:
            ko = datetime.fromisoformat(ko.replace("Z", "+00:00"))
        except ValueError:
            ko = None
    if ko is not None and ko.tzinfo is None:
        ko = ko.replace(tzinfo=timezone.utc)
    return ComboLeg(
        match_id=str(rec.match_id),
        match_label=str(getattr(rec, "match_label", "") or rec.match_id),
        league=str(getattr(rec, "league_label", "") or ""),
        kickoff_utc=ko,
        market_key=str(rec.market_key),
        selection=str(rec.selection),
        odds=float(rec.odds),
        model_prob=float(rec.model_prob),
        ev=float(getattr(rec, "ev", 0.0) or 0.0),
        edge=float(getattr(rec, "edge", 0.0) or 0.0),
        confidence=float(getattr(rec, "confidence", 0.0) or 0.0),
        value_score=float(consc.get("value_score") or 0.0),
        bookmaker=str(getattr(rec, "bookmaker", "") or ""),
        strong=bool(consc.get("strong")),
        verdict=str(consc.get("verdict") or ""),
    )


def leg_eligible(leg: ComboLeg, cfg, now: Optional[datetime] = None) -> bool:
    """Vrai si la jambe respecte toutes les gates par jambe."""
    if leg.verdict and leg.verdict != "CONFIRM":
        return False
    if bool(cfg.get("combo.require_strong", True)) and not leg.strong:
        return False
    if leg.value_score < _f(cfg, "min_conscience_score", 60.0):
        return False
    if leg.ev < _f(cfg, "min_leg_ev", 0.06):
        return False
    if leg.edge < _f(cfg, "min_leg_edge", 0.05):
        return False
    if leg.edge > _f(cfg, "max_leg_edge", 0.20) + 1e-9:
        return False
    if leg.confidence < _f(cfg, "min_leg_confidence", 0.70):
        return False
    if not (_f(cfg, "min_leg_prob", 0.30) <= leg.model_prob <= _f(cfg, "max_leg_prob", 0.85)):
        return False
    if not (_f(cfg, "min_leg_odds", 1.30) <= leg.odds <= _f(cfg, "max_leg_odds", 3.50)):
        return False
    if not leg.bookmaker:
        return False
    if now is not None and leg.kickoff_utc is not None:
        ko = leg.kickoff_utc
        if ko.tzinfo is None:
            ko = ko.replace(tzinfo=timezone.utc)
        if ko < now + timedelta(hours=_f(cfg, "min_kickoff_hours", 1.0)):
            return False
        if ko > now + timedelta(hours=_f(cfg, "window_hours", 36.0)):
            return False
    return True


def select_combo(legs: List[ComboLeg], cfg, now: Optional[datetime] = None) -> Optional[Combo]:
    """Meilleur combiné admissible, ou None si aucun ne passe les gates."""
    if not bool(cfg.get("combo.enabled", True)):
        return None
    eligible = [l for l in legs if leg_eligible(l, cfg, now)]
    # un seul pick par match : on garde la meilleure EV a confidence egale
    by_match: Dict[str, ComboLeg] = {}
    for l in eligible:
        cur = by_match.get(l.match_id)
        if cur is None or (l.ev, l.confidence) > (cur.ev, cur.confidence):
            by_match[l.match_id] = l
    pool = sorted(by_match.values(), key=lambda l: (l.ev, l.confidence), reverse=True)
    pool = pool[: max(2, _i(cfg, "top_n_legs", 12))]
    if len(pool) < 2:
        return None

    min_legs = max(2, _i(cfg, "min_legs", 2))
    max_legs = max(min_legs, _i(cfg, "max_legs", 4))
    min_odds = _f(cfg, "min_odds", 10.0)
    max_odds = _f(cfg, "max_odds", 60.0)
    min_prob = _f(cfg, "min_prob", 0.08)
    min_ev = _f(cfg, "min_ev", 0.05)
    # Plafond d'EV : une EV conjointe aberrante (ex. +145%) = signal que les
    # probabilites du modele sont surconfiantes, pas une aubaine. Au-dela de
    # combo.max_ev on refuse le combine plutot que d'envoyer un pari "trop beau".
    max_ev = _f(cfg, "max_ev", 0.80)

    best = None
    best_key = None
    for size in range(min_legs, min(max_legs, len(pool)) + 1):
        for combo in itertools.combinations(pool, size):
            odds, prob, ev, edge = combo_metrics(list(combo))
            if odds < min_odds or odds > max_odds:
                continue
            if prob < min_prob or ev < min_ev or ev > max_ev:
                continue
            key = (round(prob, 9), round(ev, 9))
            if best_key is None or key > best_key:
                best, best_key = list(combo), key
    if best is None:
        return None
    odds, prob, ev, edge = combo_metrics(best)
    kelly = ev / (odds - 1.0) if odds > 1.0 else 0.0
    stake = max(0.0, min(_f(cfg, "kelly_fraction", 0.10) * max(0.0, kelly),
                         _f(cfg, "max_stake_units", 0.5)))
    # Plancher : une mise nulle n'a pas de sens (arrondi Kelly) ; on aligne sur
    # le plancher des recos simples (0.1 u) sans jamais depasser le plafond.
    stake = round(max(0.05, stake), 2)
    return Combo(legs=best, odds=round(odds, 4), model_prob=round(prob, 6),
                 ev=round(ev, 6), edge=round(edge, 6), stake_units=stake)


def build_combo(db, cfg, log=None, now: Optional[datetime] = None) -> Optional[Combo]:
    """Construit le combiné du jour a partir des recommandations en base."""
    now = now or utcnow()
    rows = db.query(
        """SELECT r.match_id, r.market_key, r.selection, r.odds, r.model_prob,
                  r.edge, r.ev, r.confidence, r.payload, r.created_at,
                  m.kickoff_utc AS ko, m.home AS home, m.away AS away,
                  m.league_label AS league_label
           FROM recommendations r JOIN matches m ON m.match_id = r.match_id""")
    latest: Dict[str, object] = {}
    for r in rows:
        prev = latest.get(r["match_id"])
        if prev is None or str(r["created_at"] or "") > str(prev["created_at"] or ""):
            latest[r["match_id"]] = r

    legs: List[ComboLeg] = []
    for r in latest.values():
        try:
            payload = json.loads(r["payload"] or "{}")
        except Exception:
            payload = {}
        consc = payload.get("conscience") or {}
        try:
            ko = datetime.fromisoformat(str(r["ko"]).replace("Z", "+00:00")) if r["ko"] else None
        except ValueError:
            ko = None
        legs.append(ComboLeg(
            match_id=str(r["match_id"]),
            match_label="%s - %s" % (r["home"] or "?", r["away"] or "?"),
            league=str(r["league_label"] or ""),
            kickoff_utc=ko,
            market_key=str(r["market_key"]),
            selection=str(r["selection"]),
            odds=float(r["odds"]),
            model_prob=float(r["model_prob"]),
            ev=float(r["ev"] or 0.0),
            edge=float(r["edge"] or 0.0),
            confidence=float(r["confidence"] or 0.0),
            value_score=float(consc.get("value_score") or 0.0),
            bookmaker=str(payload.get("bookmaker") or ""),
            strong=bool(consc.get("strong")),
            verdict=str(consc.get("verdict") or ""),
        ))
    combo = select_combo(legs, cfg, now=now)
    if log is not None:
        n_ok = sum(1 for l in legs if leg_eligible(l, cfg, now))
        if combo is None:
            log.info("Combo : aucun combiné admissible (recs=%d, jambes éligibles=%d)", len(legs), n_ok)
        else:
            log.info("Combo : %d jambes, cote %.2f, proba %.1f%%, EV %+.1f%%",
                     len(combo.legs), combo.odds, combo.model_prob * 100, combo.ev * 100)
    return combo
