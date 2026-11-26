# -*- coding: utf-8 -*-
"""Source Sofascore (API non officielle) — OPTIONNELLE, degradation gracieuse.

Verifie live le 2026-11-26 : api.sofascore.com renvoie 403 depuis certains reseaux
et api.sofascore.app repond 200 avec corps vide -> l'adapteur peut donc etre
inactif selon l'IP. Le routeur le contourne sans casser le pipeline ; si un
endpoint repond, il enrichit : compos, joueurs absents, arbitre (cartons),
statistiques de matchs passes (corners/cartons/tirs/xG) pour ligues hors football-data.
"""
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional

from ..models import Match, MatchStats, Quote, utcnow
from ..normalize import norm_team
from .base import SourceAdapter

HOSTS = ["https://api.sofascore.com", "https://api.sofascore.app"]

# Mapping souple des cles de statistiques SofaScore
STAT_KEY_MAP = {
    "expected goals": "xg",
    "corner kicks": "corners",
    "corners": "corners",
    "total shots": "shots",
    "shots on target": "sot",
    "yellow cards": "yellows",
    "red cards": "reds",
    "big chances created": "bigchances",
}


def _sget(fetcher, path: str, kind: str, respect_robots=False):
    """GET sur le premier hote SofaScore qui repond (memo de l'hote valide)."""
    for host in HOSTS:
        res = fetcher.get(f"{host}{path}", kind=kind, respect_robots=respect_robots)
        if res is not None and res.status == 200 and len(res.text) > 50:
            SofaSource.working_host = host
            try:
                return res.json()
            except Exception:
                continue
    return None


class SofaSource(SourceAdapter):
    name = "sofascore"
    priority = 20
    working_host = None

    # ---------- decouverte (securisee : seulement si un hote repond vraiment) ----------
    def fetch_day_matches(self, d: date) -> List[Match]:
        j = _sget(self.fetch, f"/api/v1/sport/football/scheduled-events/{d.isoformat()}",
                  "sofa_events")
        if not j:
            self._fail("scheduled-events vide/bloque")
            return []
        evs = j.get("events") or []
        if not evs:
            self._fail("0 evenements")
            return []
        self._ok()
        out = []
        for ev in evs:
            try:
                ko = datetime.fromtimestamp(ev.get("startTimestamp", 0), tz=timezone.utc)
                h = (ev.get("homeTeam") or {}).get("name") or ""
                a = (ev.get("awayTeam") or {}).get("name") or ""
                if not h or not a:
                    continue
                tour = ev.get("tournament") or {}
                cat = (tour.get("category") or {}).get("name") or ""
                league = f"sofa:{cat}/{tour.get('name', '')}".strip()
                st = (ev.get("status") or {}).get("type") or "scheduled"
                stmap = {"notstarted": "scheduled", "inprogress": "live", "finished": "finished"}
                hn, an = norm_team(h), norm_team(a)
                m = Match(match_id=f"sofa:{ev.get('id')}", source=self.name,
                          kickoff_utc=ko, home=h, away=a, home_norm=hn, away_norm=an,
                          league=league, status=stmap.get(st, "scheduled"),
                          alt_ids={self.name: str(ev.get('id'))})
                m.raw = {"homeTeamId": (ev.get("homeTeam") or {}).get("id")}
                out.append(m)
            except Exception:
                continue
        return out

    # ---------- compos / absences / arbitre ----------
    def fetch_lineups(self, match) -> Optional[dict]:
        eid = (match.alt_ids or {}).get(self.name)
        if not eid:
            return None
        j = _sget(self.fetch, f"/api/v1/event/{eid}/lineups", "sofa_lineups")
        if not j or not isinstance(j, dict):
            return None
        players = j.get("players") or []
        raw = getattr(match, "raw", {}) or {}
        out = {"confirmed": bool(j.get("confirmed")),
               "starters_home": [], "starters_away": []}
        for p in players:
            team_id = str(p.get("teamId") or "")
            name = ((p.get("player") or {}).get("name")) or ""
            if not name:
                continue
            side = "starters_home" if team_id == str(raw.get("homeTeamId", "")) \
                else "starters_away"
            out[side].append(name)
        return out if (out["starters_home"] or out["starters_away"]) else None

    def fetch_injuries(self, match) -> Optional[dict]:
        eid = (match.alt_ids or {}).get(self.name)
        if not eid:
            return None
        j = _sget(self.fetch, f"/api/v1/event/{eid}/missing-players", "sofa_missing")
        if not j or not isinstance(j, dict):
            return None
        mp = j.get("missingPlayers") or j.get("missing_players") or []
        if not mp:
            return None
        out: Dict[str, List[dict]] = {}
        for p in mp:
            team = ((p.get("team") or {}).get("name")) or ""
            player = ((p.get("player") or {}).get("name")) or ""
            reason = p.get("reason") or p.get("type") or ""
            if team and player:
                out.setdefault(norm_team(team), []).append(
                    {"player": player, "status": str(reason)})
        return out or None

    def referee_info(self, match) -> Optional[dict]:
        eid = (match.alt_ids or {}).get(self.name)
        if not eid:
            return None
        j = _sget(self.fetch, f"/api/v1/event/{eid}", "sofa_event")
        if not j:
            return None
        ev = j.get("event") or {}
        ref = ev.get("referee") or {}
        name = ref.get("name")
        if not name:
            return None
        games = ref.get("games") or 0
        y = ref.get("yellowCards") or 0
        r = ref.get("redCards") or 0
        ypm = (y / games) if games else None
        rpm = (r / games) if games else None
        return {"name": name, "n": games, "yellows_per_match": ypm, "reds_per_match": rpm}

    # ---------- historique pour equipes hors football-data ----------
    def team_history(self, team_id: int, limit: int = 8) -> List[MatchStats]:
        j = _sget(self.fetch, f"/api/v1/team/{team_id}/events/last/0", "sofa_events")
        if not j:
            return []
        events = [e for e in (j.get("events") or [])
                  if (e.get("status") or {}).get("type") == "finished"][:limit]
        out: List[MatchStats] = []
        for e in events:
            st = _sget(self.fetch, f"/api/v1/event/{e.get('id')}/statistics", "sofa_stats")
            if not st:
                continue
            sides = {"home": {}, "away": {}}
            for grp in st.get("statistics") or []:
                if (grp.get("period") or "ALL") != "ALL":
                    continue
                for it in grp.get("statisticsItems") or []:
                    key = (it.get("key") or it.get("name") or "").lower()
                    mapped = None
                    for k, v in STAT_KEY_MAP.items():
                        if k in key:
                            mapped = v
                            break
                    if not mapped:
                        continue
                    sides["home"][mapped] = it.get("home")
                    sides["away"][mapped] = it.get("away")
            home_id, away_id = (e.get("homeTeam") or {}).get("id"), (e.get("awayTeam") or {}).get("id")
            for side, team_id_side in (("home", home_id), ("away", away_id)):
                if team_id_side != team_id:
                    continue
                s = sides[side]
                opp = sides["away" if side == "home" else "home"]
                hg = (e.get("homeScore") or {}).get("current")
                ag = (e.get("awayScore") or {}).get("current")
                is_home = side == "home"
                out.append(MatchStats(
                    date=datetime.fromtimestamp(e.get("startTimestamp", 0), tz=timezone.utc)
                    .date().isoformat(),
                    league="sofa", opponent_norm=str(away_id if is_home else home_id),
                    is_home=is_home,
                    goals_for=hg if is_home else ag, goals_against=ag if is_home else hg,
                    xg_for=s.get("xg"), xg_against=opp.get("xg"),
                    shots_for=s.get("shots"), shots_against=opp.get("shots"),
                    sot_for=s.get("sot"), sot_against=opp.get("sot"),
                    corners_for=s.get("corners"), corners_against=opp.get("corners"),
                    yellows=s.get("yellows"), opp_yellows=opp.get("yellows"),
                    reds=s.get("reds"), opp_reds=opp.get("reds")))
        return out
