# -*- coding: utf-8 -*-
"""Agent Marche ("scout_marche") : lit le marche comme un trader.

- Consensus de-vige : il enleve la marge des bookmakers pour comparer la
  probabilite IMPLICITE du marche a celle du modele. Si le marche contredit
  nettement le modele (>5 points), il le dit : c'est exactement le doute qu'une
  "value" merite d'etre challengee.
- Drift : il suit le MOUVEMENT des cotes (odds_history) : une cote qui se
  raccourcit = de l'argent arrive (soutien), une cote qui s'envole = le marche
  se deflecte (alerte).
- Line-shopping : meilleure cote vs moyenne (info).
"""
from typing import Dict, List

from ..engine.market import is_ignored_book
from .base import AgentFinding, BaseAgent

SIBLINGS = {
    "1X2": ("HOME", "DRAW", "AWAY"),
    "TOTAL": ("OVER", "UNDER"),
    "AH": ("HOME", "AWAY"),
    "BTTS": ("YES", "NO"),
    "TEAM_TOTAL_HOME": ("OVER", "UNDER"),
    "TEAM_TOTAL_AWAY": ("OVER", "UNDER"),
}


class MarketAgent(BaseAgent):
    name = "scout_marche"

    def find(self, match, ctx: Dict) -> List[AgentFinding]:
        rec = ctx.get("rec")
        if rec is None:
            return []
        out: List[AgentFinding] = []
        bquotes = ctx.get("best_quotes") or {}
        sib = SIBLINGS.get(rec.market_key)

        # --- consensus de-vige sur le marche du pari propose ---
        if sib:
            raw: Dict[str, float] = {}
            for o in sib:
                q = bquotes.get((rec.market_key, rec.line, o))
                try:
                    odds = float(q.get("odds")) if q else 0.0
                except Exception:
                    odds = 0.0
                if odds > 1.001:
                    raw[o] = 1.0 / odds
            s = sum(raw.values())
            if len(raw) >= max(2, len(sib) - 1) and s > 1.001:
                fair = {o: qi / s for o, qi in raw.items()}
                fp = fair.get(rec.outcome)
                if fp is not None and rec.model_prob > 0:
                    gap = rec.model_prob - fp
                    if abs(gap) >= 0.05:
                        st = "for" if gap > 0 else "against"
                        out.append(AgentFinding(
                            self.name, "market_gap",
                            "Marche %s a %.0f%% implicite vs %.0f%% modele (%+d pts)"
                            % (rec.outcome, fp * 100, rec.model_prob * 100,
                               round(gap * 100)),
                            st, self._w(min(0.9, abs(gap) / 0.10) * 0.8),
                            scoreable=True, match_id=match.match_id))

        # --- drift des cotes sur le pari retenu (odds_history, ancien -> recent) ---
        # Une seule serie d'un bookmaker REEL : les pseudo-books (Max/Avg) et
        # les cotes de cloture sont exclus, et deux books ne sont jamais
        # melanges dans la meme serie (l'ecart entre books n'est pas un
        # mouvement de marche). Meme calcul que le selecteur (_drift_factor).
        hist = ctx.get("odds_hist") or []
        from ..engine.selector import _drift_factor
        drift = _drift_factor(hist, rec.market_key, rec.line, rec.outcome) if hist else None
        if drift is not None:
            chg, _npts = drift
            if chg <= -0.05:
                out.append(AgentFinding(
                    self.name, "drift",
                    "Cote raccourcie de %.0f%% : de l'argent arrive sur ce pari"
                    % (-chg * 100),
                    "for", self._w(min(0.7, abs(chg) * 4.0)), scoreable=True,
                    match_id=match.match_id))
            elif chg >= 0.10:
                out.append(AgentFinding(
                    self.name, "drift",
                    "Cote allongee de %.0f%% : le marche se deflecte" % (chg * 100),
                    "against", self._w(min(0.7, chg * 3.0)), scoreable=True,
                    match_id=match.match_id))

        # --- steam : mouvement du CONSENSUS de-vige (pas d'un seul book) ---
        # Un book isole qui bouge = bruit ; tout le consensus qui glisse vers
        # notre pari = argent informe ("steam"). On compare la proba fair du
        # consensus au premier et au dernier snapshot de odds_history.
        if sib:
            try:
                from ..engine.market import canonical_line, consensus_from_quotes
                snaps: Dict[str, List[Dict]] = {}
                for r in (ctx.get("odds_hist") or []):
                    try:
                        if r.get("market_key") != rec.market_key:
                            continue
                        if (r.get("line") is None) != (rec.line is None):
                            continue
                        if rec.line is not None and \
                                abs(float(r.get("line")) - float(rec.line)) > 1e-9:
                            continue
                        ts = str(r.get("fetched_at") or "")
                        if not ts:
                            continue
                        snaps.setdefault(ts, []).append(r)
                    except Exception:
                        continue
                if len(snaps) >= 2:
                    times = sorted(snaps)
                    key = (rec.market_key,
                           canonical_line(rec.market_key, rec.line, rec.outcome),
                           rec.outcome)

                    def _fair(ts):
                        qs = [{"market_key": x.get("market_key"), "line": x.get("line"),
                               "outcome": x.get("outcome"),
                               "decimal_odds": x.get("decimal_odds"),
                               "bookmaker": x.get("bookmaker")} for x in snaps[ts]]
                        return consensus_from_quotes(qs, min_books=1).get(key)

                    f0, f1 = _fair(times[0]), _fair(times[-1])
                    if f0 is not None and f1 is not None:
                        move = f1 - f0
                        if move >= 0.03:
                            out.append(AgentFinding(
                                self.name, "steam",
                                "Consensus +%d pts vers ce pari (argent informe)"
                                % round(move * 100),
                                "for", self._w(min(0.8, move * 10)),
                                scoreable=True, match_id=match.match_id))
                        elif move <= -0.03:
                            out.append(AgentFinding(
                                self.name, "steam",
                                "Consensus %d pts contre ce pari : le marche s'en detourne"
                                % round(move * 100),
                                "against", self._w(min(0.8, abs(move) * 10)),
                                scoreable=True, match_id=match.match_id))
            except Exception:
                pass

        # --- line-shopping : meilleure cote vs moyenne des bookmakers ---
        # Seuls les bookmakers REELS comptent : un pseudo-book (Max/Avg) ou une
        # cote de cloture fausserait la moyenne et la comparaison.
        try:
            if rec.line is None:
                rows = self.db.query(
                    "SELECT decimal_odds, bookmaker FROM quotes WHERE match_id=? "
                    "AND market_key=? AND outcome=? AND line IS NULL",
                    (match.match_id, rec.market_key, rec.outcome))
            else:
                rows = self.db.query(
                    "SELECT decimal_odds, bookmaker FROM quotes WHERE match_id=? "
                    "AND market_key=? AND outcome=? AND line=?",
                    (match.match_id, rec.market_key, rec.outcome, float(rec.line)))
            vals = [float(r["decimal_odds"]) for r in rows
                    if r["decimal_odds"] and float(r["decimal_odds"]) > 1.001
                    and not is_ignored_book(r["bookmaker"] or "")]
            if len(vals) >= 3:
                best, avg = max(vals), sum(vals) / len(vals)
                if avg > 0 and best / avg > 1.06:
                    out.append(AgentFinding(
                        self.name, "line_shopping",
                        "Meilleure cote +%.0f%% au-dessus de la moyenne du marche "
                        "(%d bookmakers)" % ((best / avg - 1) * 100, len(vals)),
                        "neutral", 0.10, match_id=match.match_id))
        except Exception:
            pass
        return out
