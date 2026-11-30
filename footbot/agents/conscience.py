# -*- coding: utf-8 -*-
"""La Conscience ("conscience") : le juge logique du bot.

Ce n'est PAS un capteur de plus : c'est le meta-agent qui arbitre. Elle
recoit le pari propose par le modele ET toutes les observations des agents
(marche, contexte, historien, verificateur), puis rend un verdict :

- CONFIRM : la value survit a l'examen -> le pari part, etiquete VALUE FORTE
  si le score de valeur est eleve ;
- DEMOTE  : des doutes reels mais non bloquants -> confiance et mise reduites ;
- REJECT  : contre-preuve dure ou contre-arguments dominants -> le pari ne
  part PAS. Un rejet n'est pas une perte : il est archive avec le pick
  complet pour etre evalue apres le match. Si le pick rejette aurait gagne,
  les regles fautives perdent du poids (la conscience se corrige elle-meme).

Score de valeur (0-100) : edge (35) + EV (25) + confiance modele (20) +
bilan des agents (20). La VALUE FORTE exige CONFIRM + score >= 65 + edge >= 7%.
"""
from dataclasses import dataclass, field
from typing import Dict, List


def _clamp(x: float, a: float = 0.0, b: float = 1.0) -> float:
    return max(a, min(b, x))


@dataclass
class Verdict:
    verdict: str                     # CONFIRM | DEMOTE | REJECT
    value_score: float               # 0..100
    reasons: List[str] = field(default_factory=list)
    rules_fired: List[str] = field(default_factory=list)
    support: float = 0.0             # somme des poids "for"
    against: float = 0.0             # somme des poids "against"
    strong: bool = False             # VALUE FORTE
    confidence_mult: float = 1.0     # applique a la reco (DEMOTE -> 0.8)
    stake_mult: float = 1.0


class Conscience:
    name = "conscience"

    def __init__(self, cfg, db, log, memory):
        self.cfg = cfg
        self.db = db
        self.log = log
        self.memory = memory

    def judge(self, rec, findings, ctx: Dict) -> Verdict:
        support = round(sum(f.weight for f in findings
                            if f.scoreable and f.stance == "for"), 3)
        against = round(sum(f.weight for f in findings
                            if f.scoreable and f.stance == "against"), 3)
        hard = [f for f in findings if (f.data or {}).get("hard")]

        edge = float(rec.edge or 0.0)
        ev = float(rec.ev or 0.0)
        conf = _clamp(float(rec.confidence or 0.0))
        net = _clamp((support - against + 1.0) / 2.0)
        value_score = (35.0 * _clamp(edge / 0.15)
                       + 25.0 * _clamp(ev / 0.12)
                       + 20.0 * conf
                       + 20.0 * net)

        rules_fired = sorted({str((f.data or {}).get("rule"))
                              for f in findings if (f.data or {}).get("rule")})
        reasons = [f.claim for f in findings if f.stance in ("for", "against")]

        verdict, cm, sm = "CONFIRM", 1.0, 1.0
        if hard:
            verdict = "REJECT"
            reasons.insert(0, "Contre-preuve dure : " + hard[0].claim)
            value_score = min(value_score, 40.0)
        elif against >= 0.30 and against > support:
            # rejet : les doutes pesent PLUS que les soutiens (dominants, pas juste presents)
            verdict = "REJECT"
            reasons.insert(0,
                           "Contre-arguments dominants (%.2f vs %.2f pour)"
                           % (against, support))
            value_score = min(value_score, 45.0)
        elif against >= 0.10:
            verdict = "DEMOTE"
            cm = sm = 0.80
            reasons.insert(0,
                           "Doute reel (%.2f) : confiance et mise reduites de 20%%"
                           % against)

        vstrong_score = float(self.cfg.get("value.vstrong_score", 65) or 65)
        vstrong_edge = float(self.cfg.get("value.vstrong_edge", 0.07) or 0.07)
        strong = (verdict == "CONFIRM"
                  and value_score >= vstrong_score
                  and edge >= vstrong_edge)

        v = Verdict(verdict, round(value_score, 1), reasons[:8], rules_fired,
                    support, against, strong, cm, sm)
        self.log.info("Conscience %s %s [%s] score=%.0f for=%.2f ag=%.2f%s",
                      v.verdict, getattr(rec, "match_label", ""),
                      rec.market_key, v.value_score, support, against,
                      " 💎VALUE FORTE" if strong else "")
        return v
