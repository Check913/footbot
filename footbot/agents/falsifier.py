# -*- coding: utf-8 -*-
"""Agent Verificateur ("verificateur") : l'avocat du diable permanent.

Sa mission : essayer de CASSER chaque value proposee, a tout prix. Dix
regles de doute, chacune alimentee par des donnees reelles deja en base.
Deux regles sont DURES (rejet immediat par la conscience) :
  - cotes perimees : le marche a bouge depuis la collecte, la value n'existe
    peut-etre plus (odds perimees = decision sur de vieilles donnees) ;
  - cote aberrante : la meilleure cote est une anomalie (erreur de feed,
    limite basse) par rapport au marche : l'edge n'est pas fiable.

Chaque regle apprend de son propre historique : un doute qui s'avere
systematiquement faux perd du poids (via conscience_lessons).
"""
import json
import statistics
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from ..engine.absences import count_absences
from .base import AgentFinding, BaseAgent


def _parse_iso(s) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(s))
    except Exception:
        return None


class FalsifierAgent(BaseAgent):
    name = "verificateur"

    # ---------- helpers ----------
    def _pick_quotes(self, match, rec) -> List[float]:
        try:
            if rec.line is None:
                rows = self.db.query(
                    "SELECT decimal_odds FROM quotes WHERE match_id=? AND market_key=? "
                    "AND outcome=? AND line IS NULL",
                    (match.match_id, rec.market_key, rec.outcome))
            else:
                rows = self.db.query(
                    "SELECT decimal_odds FROM quotes WHERE match_id=? AND market_key=? "
                    "AND outcome=? AND line=?",
                    (match.match_id, rec.market_key, rec.outcome, float(rec.line)))
            return [float(r["decimal_odds"]) for r in rows
                    if r["decimal_odds"] and float(r["decimal_odds"]) > 1.001]
        except Exception:
            return []

    def _market_margin(self, rec, bquotes) -> Optional[float]:
        sib = {"1X2": ("HOME", "DRAW", "AWAY"), "TOTAL": ("OVER", "UNDER"),
               "AH": ("HOME", "AWAY"), "BTTS": ("YES", "NO")}.get(rec.market_key)
        if not sib:
            return None
        tot = 0.0
        n = 0
        for o in sib:
            q = bquotes.get((rec.market_key, rec.line, o))
            try:
                odds = float(q.get("odds")) if q else 0.0
            except Exception:
                odds = 0.0
            if odds > 1.001:
                tot += 1.0 / odds
                n += 1
        if n >= max(2, len(sib) - 1) and tot > 1.0:
            return tot - 1.0
        return None

    def _latest_stat_date(self, tnorm: str) -> Optional[str]:
        if not tnorm:
            return None
        try:
            rows = self.db.query(
                "SELECT MAX(date) AS d FROM team_stats WHERE team_norm=?", (tnorm,))
            return rows[0]["d"] if rows and rows[0]["d"] else None
        except Exception:
            return None

    # ---------- les 10 regles ----------
    def find(self, match, ctx: Dict) -> List[AgentFinding]:
        rec = ctx.get("rec")
        if rec is None:
            return []
        now = ctx.get("now") or datetime.now(timezone.utc)
        f = self._f
        cfg = self.cfg
        alerts: List[AgentFinding] = []

        # 1. cotes perimees (DUR) : decision sur des donnees trop vieilles
        qfa = _parse_iso(ctx.get("quotes_fetched_at"))
        if qfa:
            age_h = (now - qfa if qfa.tzinfo else now.replace(tzinfo=None) - qfa)
            age_h = age_h.total_seconds() / 3600.0
            if age_h > self._cfgf("falsifier.max_quote_age_h", 48):
                alerts.append(f("stale_quotes", True,
                                "Cotes vieilles de %.0f h : la value a peut-etre disparu du marche"
                                % age_h))

        # 2. cote aberrante vs mediane du marche (DUR)
        vals = self._pick_quotes(match, rec)
        if len(vals) >= 2:
            best, med = max(vals), statistics.median(vals)
            if med > 0 and best > med * (1 + self._cfgf("falsifier.outlier_dev", 0.30)):
                alerts.append(f("odds_outlier", True,
                                "Cote %.2f aberrante (mediane %.2f sur %d books) : anomalie probable"
                                % (best, med, len(vals))))

        # 3. historique trop mince
        n_min = min(int(ctx.get("n_hist_home") or 0), int(ctx.get("n_hist_away") or 0))
        if n_min < int(self._cfgf("falsifier.thin_history", 8)):
            alerts.append(f("thin_history", False,
                            "Historique mince (%d matchs) : profils fragiles" % n_min))

        # 4. drift contraire au pari
        pts = []
        for r in (ctx.get("odds_hist") or []):
            try:
                if r.get("market_key") != rec.market_key or r.get("outcome") != rec.outcome:
                    continue
                rl = r.get("line")
                if (rl is None) != (rec.line is None):
                    continue
                if rec.line is not None and abs(float(rl) - float(rec.line)) > 1e-9:
                    continue
                o = float(r.get("decimal_odds") or 0)
                if o > 1.001:
                    pts.append((str(r.get("fetched_at") or ""), o))
            except Exception:
                continue
        if len(pts) >= 4:
            pts.sort(key=lambda t: t[0])
            chg = (pts[-1][1] - pts[0][1]) / pts[0][1]
            if chg >= self._cfgf("falsifier.drift_against", 0.12):
                alerts.append(f("drift_against", False,
                                "Cote montee de %.0f%% sur les dernieres releves : le marche fuit ce pari"
                                % (chg * 100)))

        # 5. calibration : le bucket du modele sous-performe historiquement
        p = float(rec.model_prob or 0)
        if p > 0:
            bucket = min(9, max(0, int(p * 10)))
            try:
                bin_ = self.db.calib_bin(bucket)
            except Exception:
                bin_ = None
            if bin_:
                n_b, hits = bin_
                if n_b >= int(self._cfgf("falsifier.calib_min_n", 8)):
                    freq = hits / n_b
                    if freq < p - self._cfgf("falsifier.calib_bad_gap", 0.06):
                        alerts.append(f("calib_bucket_bad", False,
                                        "Calibration : ce bucket realise %.0f%% au lieu de %.0f%% annonce"
                                        % (freq * 100, p * 100)))

        # 6. completude insuffisante
        comp = float(ctx.get("completeness") or 0)
        if comp and comp < self._cfgf("falsifier.low_completeness", 0.65):
            alerts.append(f("low_completeness", False,
                            "Donnees incomplete (%.0f%%) : analyse fragile" % (comp * 100)))

        # 7. biais inter-ligues signale par le moteur
        if any("inter-ligues" in str(r) for r in (ctx.get("risks") or [])):
            alerts.append(f("inter_league", False,
                            "Signal inter-ligues : calibration approximative"))

        # 8. absences lourdes sur l'equipe soutenue
        injuries = ctx.get("injuries") or {}
        if injuries:
            try:
                mh = count_absences(injuries, match.home_norm)
                ma = count_absences(injuries, match.away_norm)
                side = mh if rec.outcome == "HOME" else (ma if rec.outcome == "AWAY" else 0)
                if side >= int(self._cfgf("falsifier.heavy_absences", 4)):
                    alerts.append(f("heavy_absences", False,
                                    "%d absences serieuses sur l'equipe soutenue" % side))
            except Exception:
                pass

        # 9. forme perimee : la derniere donnee d'equipe date de trop longtemps
        max_age_d = self._cfgf("falsifier.stale_form_days", 21)
        cutoff = (now - timedelta(days=max_age_d)).date().isoformat()
        for tnorm, tname in ((match.home_norm, match.home), (match.away_norm, match.away)):
            d = self._latest_stat_date(tnorm)
            if d and d < cutoff:
                alerts.append(f("stale_form", False,
                                "Derniere donnee de %s date du %s (forme perimee)" % (tname, d)))
                break

        # 10. marche peu liquide (marge elevee)
        margin = self._market_margin(rec, ctx.get("best_quotes") or {})
        if margin is not None and margin > self._cfgf("falsifier.max_margin", 0.12):
            alerts.append(f("market_margin", False,
                            "Marge bookmakers %.0f%% : marche peu liquide, cotes peu fiables"
                            % (margin * 100)))

        out: List[AgentFinding] = alerts
        if alerts:
            out.append(AgentFinding(
                self.name, "falsification",
                "Verification : %d test(s), %d alerte(s)" % (10, len(alerts)),
                "neutral", 0.10, match_id=match.match_id))
        return out

    def _f(self, rule: str, hard: bool, claim: str) -> AgentFinding:
        """Une regle qui se declenche = un doute against (scoreable pour apprendre)."""
        w = 0.9 if hard else 0.35
        # une regle qui se trompe souvent perd du poids (lecon apprise)
        try:
            w *= self.memory.lesson_weight(rule)
        except Exception:
            pass
        return AgentFinding(self.name, "rule", claim, "against", self._w(w),
                            scoreable=True, data={"rule": rule, "hard": hard})
