# -*- coding: utf-8 -*-
"""Memoire des agents : credibilite par agent + lecons de la conscience.

- agent_weight : chaque affirmation d'un agent est ponderee par sa precision
  passe (EMWA mise a jour a chaque resultat reel). Un agent debutant pese
  0.675 (acc=0.5), un agent qui voit tout juste pese 1.0, un agent qui se
  trompe descend vers 0.35. Jamais a zero : meme un agent faible garde la
  parole, la conscience arbitre.
- rule_weight : chaque regle du verificateur apprend si ses rejets etaient
  justifies (les lecons "wrong" affaiblissent la regle, jusqu'a 0.6).
"""
from typing import Dict


def _clamp(x: float, a: float, b: float) -> float:
    return max(a, min(b, x))


class AgentMemory:
    def __init__(self, db):
        self.db = db

    # ---------- credibilite des agents ----------
    def agent_weight(self, agent: str) -> float:
        s = self.db.agent_score(agent)
        acc = float(s.get("acc", 0.5)) if s else 0.5
        return _clamp(0.35 + acc * 0.65, 0.35, 1.0)

    def record_claim(self, agent: str, hit_adj: float) -> None:
        """Enregistre l'issue d'une affirmation scoreable (1 juste, 0 faux, 0.5 push)."""
        try:
            self.db.agent_bump(agent, hit_adj)
        except Exception:
            pass

    def agent_accuracy(self, agent: str) -> float:
        s = self.db.agent_score(agent)
        return float(s.get("acc", 0.5)) if s else 0.5

    # ---------- lecons de la conscience ----------
    def lesson_weight(self, rule: str) -> float:
        """Poids multiplicatif d'une regle selon son historique (0.6..1.2)."""
        row = {}
        try:
            row = (self.db.lessons() or {}).get(rule) or {}
        except Exception:
            return 1.0
        n_rej = int(row.get("n_reject", 0) or 0)
        n_rej_w = int(row.get("n_reject_wrong", 0) or 0)
        n_sup = int(row.get("n_support", 0) or 0)
        n_sup_w = int(row.get("n_support_wrong", 0) or 0)
        total = n_rej + n_sup
        if total <= 0:
            return 1.0
        correct = (n_rej - n_rej_w) + (n_sup - n_sup_w)
        rate = correct / float(total)
        return _clamp(0.5 + rate, 0.6, 1.2)

    def lesson(self, rule: str, fired_against: bool, correct: bool) -> None:
        """Enregistre l'issue d'une regle (fired_against=regle de doute)."""
        if not rule:
            return
        field = ("n_reject" if fired_against else "n_support")
        if not correct:
            field += "_wrong"
        try:
            self.db.lesson_bump(rule, field)
        except Exception:
            pass
