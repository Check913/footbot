# -*- coding: utf-8 -*-
"""Registre de preuves : chaque fait horodaté, sourcé et stocké en DB.
Calcule aussi la complétude des micro-données (0..1) par composants pondérés."""
from datetime import datetime, timezone
from typing import Dict, List, Optional

from .models import Evidence

WEIGHTS = {
    "history": 0.26,   # historique de résultats (buts/xG) des deux équipes
    "odds": 0.20,      # cotes disponibles
    "elo": 0.05,       # Elo interne (calculé depuis team_stats + résultats ESPN)
    "external_elo": 0.04,  # Elo externe corroboré (ClubElo) — les deux équipes présentes
    "xg": 0.09,
    "corners": 0.09,
    "referee": 0.07,
    "cards": 0.05,
    "shots": 0.05,
    "injuries": 0.05,
    "lineups": 0.03,
    "rest": 0.02,
}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class EvidenceStore:
    def __init__(self, db):
        self.db = db

    def add(self, match_id: str, kind: str, label: str, value, source: str,
            url: str = "") -> Evidence:
        ev = Evidence(kind=kind, label=label, value=value, source=source,
                      url=url, fetched_at=now_utc(), match_id=match_id)
        ev.evidence_id = self.db.add_evidence(ev)
        return ev

    def for_match(self, match_id: str) -> List[dict]:
        return self.db.evidence_for(match_id)


def completeness_score(kinds_present: List[str]) -> float:
    s = 0.0
    for k, w in WEIGHTS.items():
        if k in kinds_present:
            s += w
    return round(min(1.0, s), 3)
