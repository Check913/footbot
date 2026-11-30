# -*- coding: utf-8 -*-
"""Agent Contexte ("scout_contexte") : ce que les cotes ne disent pas.

Il scrute le monde REEL autour du match :
- asymetrie d'absences (multi-sources, deja en base) ;
- congestion de calendrier (matchs serres sur 10 jours -> rotation probable) ;
- classements officiels scrapes sur l'API ESPN (cache 24 h, budget borne) :
  un ecart de classement important contre l'equipe soutenue est un signal
  que le modele purement statistique peut manquer.
"""
import re
from datetime import timedelta
from typing import Dict, List, Optional

from ..engine.absences import count_absences
from .base import AgentFinding, BaseAgent

_ESPN_SLUG = re.compile(r"^[a-z0-9]+\.[a-z0-9.]+$")


class ContextAgent(BaseAgent):
    name = "scout_contexte"

    # ---------- absences ----------
    def _absence_findings(self, match, rec, ctx) -> List[AgentFinding]:
        out: List[AgentFinding] = []
        injuries = ctx.get("injuries") or {}
        if not injuries:
            return out
        try:
            mh = count_absences(injuries, match.home_norm)
            ma = count_absences(injuries, match.away_norm)
        except Exception:
            return out
        if mh == 0 and ma == 0:
            return out
        side = None
        if rec.outcome == "HOME":
            side, other, name = mh, ma, match.home
        elif rec.outcome == "AWAY":
            side, other, name = ma, mh, match.away
        if side is not None and side - other >= 2:
            out.append(AgentFinding(
                self.name, "absences",
                "%s compte %d absence(s) serieuse(s) contre %d pour l'adversaire"
                % (name, side, other),
                "against", self._w(min(0.7, 0.18 * (side - other))),
                scoreable=True, match_id=match.match_id))
        # totaux : deux attaques amputees -> les buts plausibles baissent
        if rec.market_key == "TOTAL" and rec.outcome == "OVER" and mh >= 3 and ma >= 3:
            out.append(AgentFinding(
                self.name, "absences",
                "Les deux attaques sont amputees (%d et %d absents) : buts attendus en baisse"
                % (mh, ma),
                "against", self._w(0.45), scoreable=True, match_id=match.match_id))
        elif rec.market_key == "TOTAL" and rec.outcome == "UNDER" and (mh >= 3 or ma >= 3):
            out.append(AgentFinding(
                self.name, "absences",
                "Absences offensives (%d dom / %d ext) : scenario under plus plausible"
                % (mh, ma),
                "for", self._w(0.35), scoreable=True, match_id=match.match_id))
        return out

    # ---------- congestion de calendrier ----------
    def _congestion_findings(self, match, rec, ctx) -> List[AgentFinding]:
        now = ctx.get("now")
        if now is None:
            return []
        out: List[AgentFinding] = []
        cutoff = (now - timedelta(days=10)).date().isoformat()
        for side_name, tnorm in (("home", match.home_norm), ("away", match.away_norm)):
            if not tnorm:
                continue
            try:
                hist = self.db.team_history(tnorm, 10)
            except Exception:
                continue
            recent = sum(1 for s in hist if (s.date or "") >= cutoff)
            if recent >= 3:
                st = "against" if \
                    ((rec.outcome == "HOME" and side_name == "home") or
                     (rec.outcome == "AWAY" and side_name == "away")) else "neutral"
                out.append(AgentFinding(
                    self.name, "congestion",
                    "%s joue %d matchs en 10 jours (calendrier serre, rotation possible)"
                    % (match.home if side_name == "home" else match.away, recent),
                    st, self._w(0.35 if st == "against" else 0.15),
                    scoreable=(st == "against"), match_id=match.match_id))
        return out

    # ---------- classements ESPN (scrape web, cache 24 h) ----------
    def _standings(self, match, ctx) -> Dict[str, Dict]:
        slug = (match.alt_ids or {}).get("espn_slug") or \
               (match.league if _ESPN_SLUG.match(match.league or "") else "")
        if not slug:
            return {}
        now = ctx.get("now")
        day = now.date().isoformat() if now else ""
        key = "standings:" + slug
        try:
            cached = self.db.kv_get(key)
            if cached and isinstance(cached, dict) and cached.get("day") == day:
                return cached.get("data") or {}
        except Exception:
            cached = None
        ad = None
        router = ctx.get("router")
        if router is not None:
            ad = next((a for a in router.adapters if a.name == "espn"), None)
        if ad is None or not hasattr(ad, "fetch_standings"):
            return {}
        try:
            data = ad.fetch_standings(slug) or {}
        except Exception as e:
            self.log.debug("standings %s : %r", slug, e)
            return {}
        if data:
            try:
                self.db.kv_set(key, {"day": day, "data": data})
            except Exception:
                pass
        return data

    def _rank_findings(self, match, rec, ctx) -> List[AgentFinding]:
        if rec.market_key not in ("1X2", "AH") or rec.outcome not in ("HOME", "AWAY"):
            return []
        table = self._standings(match, ctx)
        if not table:
            return []
        rh = (table.get(match.home_norm) or {}).get("rank")
        ra = (table.get(match.away_norm) or {}).get("rank")
        if not isinstance(rh, int) or not isinstance(ra, int):
            return []
        supported, other, sname = (rh, ra, match.home) if rec.outcome == "HOME" \
            else (ra, rh, match.away)
        gap = supported - other   # positif = l'equipe soutenue est mal classee
        if abs(gap) < 5:
            return []
        st = "against" if gap >= 5 else "for"
        claim = ("Classement : %s est %d%s, l'adversaire %d%s (ecart de %d places)"
                 % (sname, supported, "e" if supported else "",
                    other, "e" if other else "", abs(gap)))
        return [AgentFinding(self.name, "standings", claim, st,
                             self._w(min(0.6, 0.08 * abs(gap))), scoreable=True,
                             match_id=match.match_id)]

    # ---------- entry ----------
    def find(self, match, ctx: Dict) -> List[AgentFinding]:
        rec = ctx.get("rec")
        if rec is None:
            return []
        out: List[AgentFinding] = []
        out += self._absence_findings(match, rec, ctx)
        out += self._congestion_findings(match, rec, ctx)
        try:
            out += self._rank_findings(match, rec, ctx)
        except Exception as e:
            self.log.debug("standings findings : %r", e)
        return out
