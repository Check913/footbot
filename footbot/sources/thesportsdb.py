# -*- coding: utf-8 -*-
"""Source TheSportsDB (clé de test publique « 123 », vérifiée live le 2026-11-27)
— agenda mondial du football multi-ligues + résultats. Utilité :
  - découverture LARGE (coupes, ligues peu couvertes ailleurs) ;
  - contre-vérification indépendante des résultats (intHomeScore/intAwayScore).
Structure plate eventsday.php ; réponse 200 vide -> rien n'est écrit."""
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional

from ..models import Match
from ..normalize import norm_team
from .base import SourceAdapter

BASE = "https://www.thesportsdb.com/api/v1/json/123"


def parse_events(j) -> List[dict]:
    out: List[dict] = []
    events = (j.get("events") or []) if isinstance(j, dict) else []
    for ev in events:
        try:
            if not isinstance(ev, dict) or (ev.get("strSport") or "") != "Soccer":
                continue
            h, a = (ev.get("strHomeTeam") or "").strip(), (ev.get("strAwayTeam") or "").strip()
            d = (ev.get("dateEvent") or "").strip()
            if not (h and a and d):
                continue
            ko = None
            ts = (ev.get("strTimestamp") or "").strip()
            if ts:
                try:
                    ko = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                    if ko.tzinfo is None:
                        ko = ko.replace(tzinfo=timezone.utc)
                    ko = ko.astimezone(timezone.utc)
                except Exception:
                    ko = None
            if ko is None:
                t = ((ev.get("strTime") or "").strip() or "00:00:00")[:8]
                try:
                    ko = datetime.strptime(f"{d} {t}", "%Y-%m-%d %H:%M:%S") \
                        .replace(tzinfo=timezone.utc)
                except Exception:
                    try:
                        ko = datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                    except Exception:
                        continue
            hg = ag = None
            try:
                if ev.get("intHomeScore") not in (None, ""):
                    hg = float(ev["intHomeScore"])
                if ev.get("intAwayScore") not in (None, ""):
                    ag = float(ev["intAwayScore"])
            except (TypeError, ValueError):
                pass
            out.append({
                "id": str(ev.get("idEvent") or ""), "ko": ko,
                "home": h, "away": a,
                "home_norm": norm_team(h), "away_norm": norm_team(a),
                "league": (ev.get("strLeague") or "").strip(),
                "status": (ev.get("strStatus") or "").strip(),
                "hg": hg, "ag": ag,
            })
        except Exception:
            continue
    return out


class TheSportsDBSource(SourceAdapter):
    name = "thesportsdb"
    priority = 20

    def _day(self, d: date) -> List[dict]:
        res = self.fetch.get(f"{BASE}/eventsday.php?d={d.isoformat()}&s=Soccer",
                             kind="tsdb_day", respect_robots=False)
        if res is None or res.status != 200:
            self._fail("eventsday")
            return []
        try:
            j = res.json()
        except Exception as e:
            self._fail(repr(e))
            return []
        evs = parse_events(j)
        self._ok()
        return evs

    def fetch_day_matches(self, d: date) -> List[Match]:
        out: List[Match] = []
        wl = self.cfg.get("sources.thesportsdb.leagues", None)
        for m in self._day(d):
            if wl is not None and m["league"] and m["league"] not in wl:
                continue   # hors championnats suivis : evite d'ingerer des
                           # centaines de matchs inutilisables (budget d'analyse)
            out.append(Match(
                match_id=(f"thesportsdb:{m['id']}" if m["id"]
                          else f"thesportsdb:{m['ko'].isoformat()}:{m['home_norm']}"),
                source=self.name, kickoff_utc=m["ko"],
                home=m["home"], away=m["away"],
                home_norm=m["home_norm"], away_norm=m["away_norm"],
                league=(m["league"].lower().replace(" ", "-") or "tsdb"),
                league_label=m["league"], alt_ids={self.name: m["id"] or ""}))
        return out

    def fetch_result(self, match) -> Optional[dict]:
        """2e avis : événement du jour (ou J+1) correspondant aux équipes."""
        if not getattr(match, "kickoff_utc", None):
            return None
        d0 = match.kickoff_utc.date()
        for dd in (d0, d0 + timedelta(days=1)):
            for m in self._day(dd):
                if (m["home_norm"] == match.home_norm
                        and m["away_norm"] == match.away_norm
                        and m["hg"] is not None and m["ag"] is not None):
                    return {"home_goals": m["hg"], "away_goals": m["ag"]}
        return None
