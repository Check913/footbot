# -*- coding: utf-8 -*-
"""Modeles de donnees du bot."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_iso_utc(s: Optional[str]) -> Optional[datetime]:
    """'2026-12-26T09:00:00Z' / '...+02:00' / '2026-12-26T09:00' -> datetime UTC.

    None si vide ou invalide (aucune exception) : utilise par le mode simulation
    du cycle CI (FOOTBOT_SIMULATE_NOW) pour rejouer une journee de matchs.
    """
    t = (s or "").strip()
    if not t:
        return None
    try:
        dt = datetime.fromisoformat(t.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass
class Match:
    match_id: str                      # id primaire (ex "fdata:E0#2026-11-27#arsenal#chelsea")
    source: str
    kickoff_utc: Optional[datetime]
    home: str
    away: str
    home_norm: str = ""
    away_norm: str = ""
    league: str = ""                   # code interne (E0, eng.1, ...)
    league_label: str = ""
    referee: Optional[str] = None
    status: str = "scheduled"          # scheduled | live | finished | unknown
    alt_ids: Dict[str, str] = field(default_factory=dict)   # source -> id source
    merged_from: List[str] = field(default_factory=list)

    def label(self) -> str:
        return f"{self.home} - {self.away}"


@dataclass
class Quote:
    match_id: str
    market_key: str                    # "1X2:HOME", "TOTAL:OVER", "AH:HOME", ...
    line: Optional[float]              # None si marche sans ligne (1X2, BTTS)
    outcome: str                       # HOME/DRAW/AWAY, OVER/UNDER, YES/NO
    decimal_odds: float
    bookmaker: str
    source: str
    fetched_at: datetime = field(default_factory=utcnow)


@dataclass
class Evidence:
    kind: str                          # form|xg|referee|injury|lineup|odds|rest|corners|cards|shots
    label: str                         # libelle lisible FR
    value: Any                         # donnees structurees
    source: str
    url: str = ""
    fetched_at: datetime = field(default_factory=utcnow)
    match_id: str = ""
    evidence_id: Optional[int] = None


@dataclass
class MatchStats:
    """Statistiques d'UN cote d'UN match historique (d'un point de vue d'equipe)."""
    date: str                          # ISO YYYY-MM-DD
    league: str
    opponent_norm: str
    is_home: bool
    goals_for: float = 0.0
    goals_against: float = 0.0
    xg_for: Optional[float] = None
    xg_against: Optional[float] = None
    shots_for: Optional[float] = None
    shots_against: Optional[float] = None
    sot_for: Optional[float] = None
    sot_against: Optional[float] = None
    corners_for: Optional[float] = None
    corners_against: Optional[float] = None
    yellows: Optional[float] = None
    opp_yellows: Optional[float] = None
    reds: Optional[float] = None
    opp_reds: Optional[float] = None
    referee: Optional[str] = None


@dataclass
class MarketEval:
    market_key: str
    line: Optional[float]
    selection: str                     # libelle humain ("Over 2.5 buts", "Victoire domicile"...)
    model_prob: float
    fair_odds: float                   # 1/p
    best_quote: Optional[Quote] = None
    ev: Optional[float] = None         # p * odds - 1
    edge: Optional[float] = None       # p - 1/odds
    playable: bool = False             # une cote reellement disponible existe
    notes: str = ""
    outcome: str = ""                  # cle canonique (HOME/DRAW/AWAY/OVER/...) pour la calibration


@dataclass
class Analysis:
    match_id: str
    lambda_home: float = 0.0
    lambda_away: float = 0.0
    corners_mean: float = 0.0
    cards_mean: float = 0.0
    completeness: float = 0.0
    missing: List[str] = field(default_factory=list)
    markets: List[MarketEval] = field(default_factory=list)
    risks: List[str] = field(default_factory=list)
    evidence: List[Evidence] = field(default_factory=list)
    no_bet_reason: Optional[str] = None


@dataclass
class Recommendation:
    match_id: str
    match_label: str
    kickoff_utc: Optional[datetime]
    league_label: str
    market_key: str
    selection: str
    line: Optional[float]
    odds: float
    model_prob: float
    edge: float
    ev: float
    confidence: float
    stake_units: float
    bookmaker: str
    outcome: str = ""                  # cle canonique du pari (calibration des buckets)
    alternates: List[Dict[str, Any]] = field(default_factory=list)
    evidence: List[Evidence] = field(default_factory=list)
    risks: List[str] = field(default_factory=list)
    conscience: Dict[str, Any] = field(default_factory=dict)  # verdict de la conscience
    agents: List[Dict[str, Any]] = field(default_factory=list)  # bilan des agents IA
    created_at: datetime = field(default_factory=utcnow)
