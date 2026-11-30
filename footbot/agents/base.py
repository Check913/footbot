# -*- coding: utf-8 -*-
"""Socle des agents IA du bot.

Chaque agent scrute des donnees REELLES (cotes deja collectees, historique en
base, APIs publiques deja integrees, classements ESPN) et emet des
AgentFinding : des observations signees, ponderees et orientees (pour/contre
le pari propose). Rien n'est invente : un agent sans donnees se tait.

La credibilite de chaque agent evolue avec ses resultats (memoire) : un agent
qui se trompe pese moins, un agent qui voit juste pese plus. C'est le coeur
de l'auto-amelioration continue demandee.
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass
class AgentFinding:
    """Une observation d'un agent sur un match / un pari propose."""
    agent: str                       # nom court ("scout_marche", "verificateur"...)
    kind: str                        # type ("market_gap", "drift", "absences", "rule"...)
    claim: str                       # libelle humain FR
    stance: str                      # "for" | "against" | "neutral" (relatif au pari)
    weight: float                    # 0..1 (deja pondere par la credibilite de l'agent)
    scoreable: bool = False          # porte une direction evaluable apres resultat
    data: Dict[str, Any] = field(default_factory=dict)   # ex {"rule": "stale_quotes", "hard": True}
    match_id: str = ""


class BaseAgent:
    """Agent de base : trouve des faits, jamais des opinions sans donnees."""
    name = "agent"

    def __init__(self, cfg, db, log, memory):
        self.cfg = cfg
        self.db = db
        self.log = log
        self.memory = memory

    def find(self, match, ctx: Dict) -> List[AgentFinding]:
        return []

    def _w(self, base: float) -> float:
        """Poids d'un finding = intensite du fait x credibilite actuelle de l'agent."""
        try:
            cred = self.memory.agent_weight(self.name)
        except Exception:
            cred = 0.675
        return round(max(0.05, min(1.0, float(base) * cred)), 3)

    def _cfgf(self, path: str, default: float) -> float:
        try:
            return float(self.cfg.get(path, default))
        except Exception:
            return default
