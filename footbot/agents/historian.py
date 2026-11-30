# -*- coding: utf-8 -*-
"""Agent Historien ("scout_historien") : la memoire des confrontations.

Il relit les face-a-face directs reels stockes en base (team_stats) et teste
si l'histoire du duel soutient ou contredit le pari propose :
- Over/Under : taux historique de matchs au-dessus de la ligne ;
- BTTS : taux de matchs ou les deux equipes marquent ;
- 1X2/AH : dominance historique d'un cote du duel.

Un H2H de moins de 4 matchs ne dit RIEN (pas de conclusion sur du vent).
"""
import json
from typing import Dict, List

from .base import AgentFinding, BaseAgent


class HistorianAgent(BaseAgent):
    name = "scout_historien"

    def _h2h(self, match) -> List[Dict]:
        try:
            rows = self.db.query(
                """SELECT team_norm, date, payload FROM team_stats
                   WHERE ((team_norm=? AND opponent_norm=?)
                       OR (team_norm=? AND opponent_norm=?))
                   ORDER BY date DESC LIMIT 10""",
                (match.home_norm, match.away_norm,
                 match.away_norm, match.home_norm))
        except Exception:
            return []
        games = []
        for r in rows:
            try:
                d = json.loads(r["payload"] or "{}")
                gf = float(d.get("goals_for") or 0)
                ga = float(d.get("goals_against") or 0)
            except Exception:
                continue
            # remettre le match dans le sens domicile/exterieur reel
            if r["team_norm"] == match.home_norm:
                hg, ag = gf, ga
            else:
                hg, ag = ga, gf
            games.append({"date": r["date"], "hg": hg, "ag": ag})
        return games

    def find(self, match, ctx: Dict) -> List[AgentFinding]:
        rec = ctx.get("rec")
        if rec is None:
            return []
        games = self._h2h(match)
        n = len(games)
        if n < 4:
            return []   # H2H trop mince : aucune conclusion
        out: List[AgentFinding] = []

        if rec.market_key == "TOTAL" and rec.line is not None:
            line = float(rec.line)
            n_over = sum(1 for g in games if g["hg"] + g["ag"] > line)
            over_rate = n_over / n
            under_rate = (n - n_over) / n   # push exclu des deux cotes
            if rec.outcome == "OVER":
                if over_rate >= 0.70:
                    out.append(self._f("Over %.1f a fait %d%% de ces duels" % (line, int(over_rate * 100)), over_rate, n, "for"))
                elif over_rate <= 0.30:
                    out.append(self._f("Over %.1f n'a fait que %d%% de ces duels" % (line, int(over_rate * 100)), over_rate, n, "against"))
            elif rec.outcome == "UNDER":
                if under_rate >= 0.70:
                    out.append(self._f("Under %.1f a fait %d%% de ces duels" % (line, int(under_rate * 100)), under_rate, n, "for"))
                elif under_rate <= 0.30:
                    out.append(self._f("Under %.1f n'a fait que %d%% de ces duels" % (line, int(under_rate * 100)), under_rate, n, "against"))

        elif rec.market_key == "BTTS":
            btts = sum(1 for g in games if g["hg"] > 0 and g["ag"] > 0) / n
            if rec.outcome == "YES":
                if btts >= 0.70:
                    out.append(self._f("BTTS dans %d%% de ces duels" % int(btts * 100), btts, n, "for"))
                elif btts <= 0.30:
                    out.append(self._f("BTTS dans seulement %d%% de ces duels" % int(btts * 100), btts, n, "against"))
            elif rec.outcome == "NO":
                no_rate = 1.0 - btts
                if no_rate >= 0.70:
                    out.append(self._f("Au moins une equipe a blanchi dans %d%% de ces duels" % int(no_rate * 100), no_rate, n, "for"))
                elif no_rate <= 0.30:
                    out.append(self._f("Blancage dans seulement %d%% de ces duels" % int(no_rate * 100), no_rate, n, "against"))

        elif rec.market_key in ("1X2", "AH"):
            hw = sum(1 for g in games if g["hg"] > g["ag"]) / n
            aw = sum(1 for g in games if g["ag"] > g["hg"]) / n
            if rec.outcome == "DRAW":
                dr = sum(1 for g in games if g["hg"] == g["ag"]) / n
                if dr >= 0.50:
                    out.append(self._f("%d%% de nuls dans ces duels" % int(dr * 100), dr, n, "for"))
                elif dr == 0.0:
                    out.append(self._f("Aucun nul en %d confrontations" % n, dr, n, "against"))
            else:
                side = "HOME" if rec.outcome == "HOME" else "AWAY"
                dom = hw if side == "HOME" else aw
                side_name = match.home if side == "HOME" else match.away
                if dom >= 0.70:
                    out.append(self._f("%s a gagne %d%% de ces confrontations" % (side_name, int(dom * 100)), dom, n, "for"))
                elif dom <= 0.30:
                    out.append(self._f("%s n'a gagne que %d%% de ces confrontations" % (side_name, int(dom * 100)), dom, n, "against"))
        return out

    def _f(self, claim: str, rate: float, n: int, stance: str) -> AgentFinding:
        """Finding H2H : intensite = ecart a 50%, cappe, pondere par la credibilite."""
        return AgentFinding(
            self.name, "h2h",
            "H2H (%d matchs) : %s" % (n, claim),
            stance, self._w(min(0.55, 0.15 + abs(rate - 0.5))), scoreable=True)
