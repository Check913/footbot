# -*- coding: utf-8 -*-
"""Source OpenLigaDB (api.openligadb.de) — API publique SANS clé, football
allemand (Bundesliga 1/2/3) : horaires UTC fiables (matchDateTimeUTC) et
résultats officiels. Double utilité :
  - découverture croisée (complète ESPN/football-data sur les ligues allemandes) ;
  - contre-vérification indépendante des résultats pour la boucle results.
Dégradation gracieuse : API vide/injoignable -> rien n'est écrit."""
from datetime import date, datetime, timezone
from typing import List, Optional

from ..models import Match
from ..normalize import norm_team
from .base import SourceAdapter

BASE = "https://api.openligadb.de"

LEAGUES = {
    "bl1": "Bundesliga 1 (ALL)",
    "bl2": "Bundesliga 2 (ALL)",
    "bl3": "3. Liga (ALL)",
}


def _utc(iso: str) -> Optional[datetime]:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def parse_match(j: dict, code: str) -> Optional[dict]:
    t1 = ((j.get("team1") or {}).get("teamName") or "").strip()
    t2 = ((j.get("team2") or {}).get("teamName") or "").strip()
    ko = _utc(j.get("matchDateTimeUTC") or "")
    if not (t1 and t2 and ko):
        return None
    return {
        "id": str(j.get("matchID") or ""),
        "ko": ko,
        "home": t1, "away": t2,
        "home_norm": norm_team(t1), "away_norm": norm_team(t2),
        "finished": bool(j.get("matchIsFinished")),
        "league": (j.get("leagueName") or code).strip(),
    }


def parse_results(j: dict) -> Optional[dict]:
    """Résultat final (resultTypeID=2 en priorité) -> {home_goals, away_goals}."""
    best = None
    for r in j.get("matchResults") or []:
        if not isinstance(r, dict):
            continue
        final = (r.get("resultTypeID") == 2)
        try:
            cand = {"home_goals": float(r["pointsTeam1"]),
                    "away_goals": float(r["pointsTeam2"])}
        except (KeyError, TypeError, ValueError):
            continue
        if final or best is None:
            best = cand
            if final:
                break
    return best


class OpenLigaDBSource(SourceAdapter):
    name = "openligadb"
    priority = 22

    def _season_matches(self, code: str, season: int) -> List[dict]:
        res = self.fetch.get(f"{BASE}/getmatchdata/{code}/{season}",
                             kind="ol_events", respect_robots=False)
        if res is None or res.status != 200:
            self._fail(f"getmatchdata {code}")
            return []
        try:
            data = res.json()
        except Exception as e:
            self._fail(repr(e))
            return []
        out: List[dict] = []
        for j in data or []:
            m = parse_match(j, code) if isinstance(j, dict) else None
            if m:
                m["code"] = code
                out.append(m)
        self._ok()
        return out

    def fetch_day_matches(self, d: date) -> List[Match]:
        season = d.year if d.month >= 7 else d.year - 1
        leagues = self.cfg.get("sources.openligadb.leagues", list(LEAGUES.keys()))
        out: List[Match] = []
        for code in leagues:
            for m in self._season_matches(code, season):
                if m["ko"].date() == d:
                    out.append(Match(
                        match_id=(f"openligadb:{code}:{m['id']}" if m["id"]
                                  else f"openligadb:{code}:{m['ko'].isoformat()}"),
                        source=self.name, kickoff_utc=m["ko"],
                        home=m["home"], away=m["away"],
                        home_norm=m["home_norm"], away_norm=m["away_norm"],
                        league=f"ol:{code}", league_label=LEAGUES.get(code, code),
                        alt_ids={self.name: m["id"] or "", "ol_code": code}))
        return out

    def fetch_result(self, match) -> Optional[dict]:
        """2e avis indépendant : par id connu, sinon recherche date+équipes."""
        if not getattr(match, "kickoff_utc", None):
            return None
        oid = (match.alt_ids or {}).get(self.name) or ""
        code = (match.alt_ids or {}).get("ol_code") or "bl1"
        ko = match.kickoff_utc
        season = ko.year if ko.month >= 7 else ko.year - 1
        rows = self._season_matches(code, season)
        for m in rows:
            if oid and m["id"] == oid:
                pass
            elif (m["ko"].date() == ko.date()
                  and m["home_norm"] == match.home_norm
                  and m["away_norm"] == match.away_norm):
                pass
            else:
                continue
            if not m["id"]:
                continue
            res = self.fetch.get(f"{BASE}/getmatchdata/{m['id']}",
                                 kind="ol_event", respect_robots=False)
            if res is None or res.status != 200:
                continue
            try:
                j = res.json()
            except Exception:
                continue
            r = parse_results(j if isinstance(j, dict) else {})
            if r:
                self._ok()
                return r
        return None
