# -*- coding: utf-8 -*-
"""AgentTeam : l'equipe d'agents IA autour du modele.

- review(match, rec, ctx) : chaque agent examine le pari propose, depose ses
  findings (signes, horodates, persistes), la conscience rend son verdict.
  REJECT -> la recommandation ne part pas (et son pick est archive pour
  evaluer plus tard si le rejet etait justifie).
- learn_from_result(match_id, hg, ag) : APRES le match, chaque affirmation
  scoreable est confrontee au resultat reel. Les agents gagnent/perdent de la
  credibilite (EMWA), les regles du verificateur gagnent/perdent du poids.
  C'est la boucle d'auto-amelioration continue : le bot compare ce qu'il
  pensait AVANT le match a ce qui s'est passe, et s'ajuste a chaque fois.
"""
import json
from typing import Dict, List, Optional, Tuple

from .conscience import Conscience
from .context import ContextAgent
from .falsifier import FalsifierAgent
from .historian import HistorianAgent
from .market import MarketAgent
from .memory import AgentMemory


class AgentTeam:
    def __init__(self, cfg, db, log, router=None):
        self.cfg = cfg
        self.db = db
        self.log = log
        self.router = router
        self.memory = AgentMemory(db)
        self.conscience = Conscience(cfg, db, log, self.memory)
        self.agents = []
        for cls in (MarketAgent, ContextAgent, HistorianAgent, FalsifierAgent):
            try:
                self.agents.append(cls(cfg, db, log, self.memory))
            except Exception as e:
                log.warning("Agent %s indisponible : %r", getattr(cls, "name", cls), e)

    # ================= examen d'un pari =================
    def review(self, match, rec, ctx: Dict) -> Tuple[object, Dict]:
        """Fait examiner la reco par tous les agents + verdict de la conscience.
        Retourne (rec|None, verdict_dict). rec=None si REJECT."""
        try:
            self.db.exec("DELETE FROM agent_findings WHERE match_id=?",
                         (match.match_id,))
        except Exception:
            pass
        findings = []
        for ag in self.agents:
            try:
                fnd = ag.find(match, ctx) or []
            except Exception as e:
                self.log.debug("agent %s : %r", getattr(ag, "name", "?"), e)
                continue
            for fd in fnd:
                fd.match_id = match.match_id
                try:
                    self.db.add_agent_finding(
                        ag.name, match.match_id, fd.kind, fd.claim, fd.stance,
                        float(fd.weight),
                        json.dumps({"scoreable": fd.scoreable, "data": fd.data},
                                   ensure_ascii=False))
                except Exception:
                    pass
                findings.append(fd)

        verdict = self.conscience.judge(rec, findings, ctx)

        # snapshot du pick AVANT verdict : servira a evaluer les rejets
        payload = {"market_key": rec.market_key, "line": rec.line,
                   "outcome": getattr(rec, "outcome", ""), "odds": rec.odds,
                   "model_prob": rec.model_prob, "edge": rec.edge, "ev": rec.ev,
                   "confidence": rec.confidence, "stake_units": rec.stake_units}
        try:
            self.db.save_verdict(match.match_id, rec.market_key, verdict.verdict,
                                 verdict.value_score, verdict.reasons, payload)
        except Exception:
            pass

        rec.conscience = {"verdict": verdict.verdict,
                          "value_score": verdict.value_score,
                          "strong": verdict.strong,
                          "reasons": verdict.reasons[:5],
                          "rules_fired": verdict.rules_fired,
                          "support": verdict.support, "against": verdict.against}
        rec.agents = [{"agent": fd.agent, "kind": fd.kind, "stance": fd.stance,
                       "weight": round(fd.weight, 2), "claim": fd.claim[:140]}
                      for fd in findings if fd.stance != "neutral"][:12]

        if verdict.verdict == "REJECT":
            self.log.info("Conscience REJETE %s [%s] : %s",
                          match.label(), rec.market_key,
                          verdict.reasons[0] if verdict.reasons else "doutes")
            return None, rec.conscience
        rec.confidence = round(min(0.99, rec.confidence * verdict.confidence_mult), 4)
        rec.stake_units = round(max(0.1, rec.stake_units * verdict.stake_mult), 2)
        return rec, rec.conscience

    # ================= apprentissage apres match =================
    def learn_from_result(self, match_id: str, hg: float, ag: float,
                          stats: Optional[dict] = None) -> int:
        """Confronte chaque verdict non evalue de CE match au resultat reel.
        `stats` : compteurs secondaires (corners, cartons, tirs) pour regler
        aussi les verdicts CORNERS / CARDS_Y / SHOTS / SHOTS_OT."""
        try:
            from ..pipeline import _hit_of   # import local : evite la circularite
        except Exception:
            return 0
        rows = self.db.query(
            "SELECT * FROM value_verdicts WHERE match_id=? AND scored=0", (match_id,))
        if not rows:
            return 0
        findings = self.db.agent_findings(match_id)
        n = 0
        for v in rows:
            try:
                payload = json.loads(v["payload"] or "{}")
            except Exception:
                payload = {}
            outcome = payload.get("outcome") or ""
            if not outcome:
                self.db.mark_verdict_scored(match_id, v["market_key"])
                continue
            hit = _hit_of(payload.get("market_key") or v["market_key"],
                          payload.get("line"), outcome, float(hg), float(ag),
                          stats=stats)
            if hit is None:
                self.db.mark_verdict_scored(match_id, v["market_key"])
                continue
            for fd in findings:
                try:
                    pl = json.loads(fd["payload"] or "{}")
                except Exception:
                    pl = {}
                if not pl.get("scoreable"):
                    continue
                st = fd["stance"]
                if st not in ("for", "against"):
                    continue
                # l'agent "for" dit que le pick passe ; l'agent "against" le contraire
                adj = hit if st == "for" else 1.0 - hit
                self.memory.record_claim(fd["agent"], adj)
                rule = (pl.get("data") or {}).get("rule")
                if rule:
                    if st == "against":
                        if hit == 1.0:
                            self.db.lesson_bump(rule, "n_reject_wrong")
                        elif hit == 0.0:
                            self.db.lesson_bump(rule, "n_reject")
                    else:
                        if hit == 1.0:
                            self.db.lesson_bump(rule, "n_support")
                        elif hit == 0.0:
                            self.db.lesson_bump(rule, "n_support_wrong")
            self.db.mark_verdict_scored(match_id, v["market_key"])
            n += 1
            self.log.info("Apprentissage agents %s : verdict %s -> hit %.1f "
                          "(%d affirmations evaluees)",
                          match_id, v["verdict"], hit, len(findings))
        return n

    # ================= maintenance =================
    def maintenance(self) -> int:
        try:
            return self.db.agent_findings_cleanup(120)
        except Exception:
            return 0
