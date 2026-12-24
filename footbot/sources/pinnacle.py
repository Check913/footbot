# -*- coding: utf-8 -*-
"""Source Pinnacle (API guest) — cotes reelles multi-marches.

Le site Pinnacle expose une API JSON publique (cle "guest" utilisee par son
propre front) qui donne, pour chaque match :
- 1X2 (moneyline) ;
- Total buts : TOUTES les lignes (2.0, 2.25, 2.5, 2.75, 3.0...) ;
- Handicap asiatique : TOUTES les lignes (0, +-0.25, +-0.5, ...) ;
- Total equipe domicile / exterieur (0.5, 1.5, 2.5, 3.5...) ;
- Corners : total corners (lignes 8.5-12.5...) ;
- BTTS (les deux equipes marquent : oui/non).

Aucune cote n'est inventee : un match introuvable, un marche ferme ou un
marche non modelise par le moteur (bookings, scores exacts, 1re mi-temps)
ne produit rien. Les prix americains sont convertis en cotes decimales.
"""
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

from ..models import Quote
from ..normalize import norm_team, similar
from .base import SourceAdapter

BASE = "https://guest.api.arcadia.pinnacle.com/0.1"
# Cle publique "guest" utilisee par le front Pinnacle (surchargeable en config).
GUEST_KEY = "CmX2KcMrXuFmNg6YFbmTxE0y9CIrOi0R"

# code interne footbot (fdata ou slug ESPN) -> nom de ligue Pinnacle
LEAGUES = {
    "E0": "England - Premier League",
    "E1": "England - Championship",
    "D1": "Germany - Bundesliga",
    "D2": "Germany - Bundesliga 2",
    "I1": "Italy - Serie A",
    "I2": "Italy - Serie B",
    "SP1": "Spain - La Liga",
    "SP2": "Spain - Segunda Division",
    "F1": "France - Ligue 1",
    "F2": "France - Ligue 2",
    "B1": "Belgium - Pro League",
    "N1": "Netherlands - Eredivisie",
    "P1": "Portugal - Primeira Liga",
    "T1": "Turkey - Super League",
    "eng.1": "England - Premier League",
    "eng.2": "England - Championship",
    "esp.1": "Spain - La Liga",
    "ita.1": "Italy - Serie A",
    "ger.1": "Germany - Bundesliga",
    "fra.1": "France - Ligue 1",
    "ned.1": "Netherlands - Eredivisie",
    "por.1": "Portugal - Primeira Liga",
    "tur.1": "Turkey - Super League",
    "sco.1": "Scotland - Premiership",
    "bel.1": "Belgium - Pro League",
    "mex.1": "Mexico - Liga MX",
    "uefa.champions": "UEFA - Champions League",
    "uefa.europa": "UEFA - Europa League",
    "uefa.europa.conf": "UEFA - Conference League",
}

_BOOK = "Pinnacle"


def american_to_decimal(v) -> Optional[float]:
    """'+490'/'-181' -> cote decimale (5.90 / 1.5525). None si invalide."""
    try:
        n = int(str(v).replace("+", "").strip())
    except Exception:
        return None
    if n == 0:
        return None
    return (1 + n / 100.0) if n > 0 else (1 + 100.0 / abs(n))


def _norm_name(s) -> str:
    return " ".join(str(s or "").lower().split())


class PinnacleSource(SourceAdapter):
    name = "pinnacle"
    priority = 12

    def __init__(self, cfg, fetcher, db, log):
        super().__init__(cfg, fetcher, db, log)
        self._memo: Dict[str, tuple] = {}
        self._league_map: Optional[Dict[str, int]] = None
        self._league_map_exp = 0.0

    # ---------- transport ----------
    def _headers(self) -> dict:
        key = str(self.cfg.get("sources.pinnacle.api_key", "") or GUEST_KEY)
        return {"Accept": "application/json", "X-API-Key": key}

    def _json(self, url: str, kind: str, memo_s: float = 0.0):
        now = time.time()
        if memo_s > 0:
            hit = self._memo.get(url)
            if hit and hit[0] > now:
                return hit[1]
        res = self.fetch.get(url, kind=kind, headers=self._headers(),
                             respect_robots=False)
        if res is None:
            self._fail("reseau")
            return None
        if res.status != 200:
            self._fail("http %s" % res.status)
            return None
        try:
            data = res.json()
        except Exception:
            self._fail("json")
            return None
        self._ok()
        if memo_s > 0:
            self._memo[url] = (now + memo_s, data)
        return data

    # ---------- ligues ----------
    def _league_ids(self) -> Dict[str, int]:
        now = time.time()
        if self._league_map is not None and now < self._league_map_exp:
            return self._league_map
        data = self._json(BASE + "/sports/29/leagues", "pin_leagues", memo_s=6 * 3600)
        out: Dict[str, int] = {}
        if isinstance(data, list):
            by_name = {_norm_name(lg.get("name")): lg.get("id")
                       for lg in data if isinstance(lg, dict) and lg.get("id") is not None}
            for code, lname in LEAGUES.items():
                nm = _norm_name(lname)
                lid = by_name.get(nm)
                if lid is None:
                    best, score = None, 0.0
                    for cand, cid in by_name.items():
                        s = similar(cand, nm)
                        if s > score:
                            best, score = cid, s
                    if score >= 0.92:
                        lid = best
                if lid is not None:
                    out[code] = int(lid)
        if out:
            self._league_map = out
            self._league_map_exp = now + 3600
            return out
        return self._league_map or {}

    # ---------- appariement du match ----------
    @staticmethod
    def _participants(m: dict):
        parts = m.get("participants") or []
        home = next((p for p in parts if _norm_name(p.get("alignment")) == "home"), None)
        away = next((p for p in parts if _norm_name(p.get("alignment")) == "away"), None)
        return home, away

    def _find_matchup(self, matchups, match):
        ko = getattr(match, "kickoff_utc", None)
        if ko is None:
            return None
        if ko.tzinfo is None:
            ko = ko.replace(tzinfo=timezone.utc)
        h_norm = match.home_norm or norm_team(match.home)
        a_norm = match.away_norm or norm_team(match.away)
        best, best_score = None, 0.0
        for m in matchups or []:
            if not isinstance(m, dict):
                continue
            if str(m.get("type") or "") != "matchup":
                continue
            if str(m.get("units") or "Regular").lower() != "regular":
                continue
            if m.get("parentId"):
                continue
            home, away = self._participants(m)
            if not home or not away:
                continue
            hm, am = str(home.get("name") or ""), str(away.get("name") or "")
            if "(corners)" in hm.lower() or "(bookings)" in hm.lower():
                continue
            try:
                mk = datetime.fromisoformat(str(m.get("startTime") or "").replace("Z", "+00:00"))
            except Exception:
                continue
            dt = abs((mk - ko).total_seconds()) / 60.0
            if dt > 90:
                continue
            hn, an = norm_team(hm), norm_team(am)
            sh = 1.0 if hn == h_norm else similar(hn, h_norm)
            sa = 1.0 if an == a_norm else similar(an, a_norm)
            if min(sh, sa) < 0.86:
                continue
            score = (sh + sa) - dt / 600.0
            if score > best_score:
                best, best_score = m, score
        return best

    # ---------- conversion en quotes ----------
    def quotes_from_payload(self, match_id: str, main_id, related: list,
                            markets: list) -> List[Quote]:
        by_id = {m.get("id"): m for m in (related or [])
                 if isinstance(m, dict) and m.get("id") is not None}

        def kind_of(mid):
            if mid is not None and main_id is not None and int(mid) == int(main_id):
                return "main"
            obj = by_id.get(mid)
            if not isinstance(obj, dict):
                return None
            if _norm_name(obj.get("units")) == "corners":
                return "corners"
            desc = _norm_name((obj.get("special") or {}).get("description"))
            if desc in ("both teams to score?", "both teams to score"):
                return "btts"
            return None

        now = datetime.now(timezone.utc)
        out: List[Quote] = []
        for mk in markets or []:
            if not isinstance(mk, dict):
                continue
            status = mk.get("status")
            if status is not None and str(status).lower() != "open":
                continue
            try:
                period = int(mk.get("period")) if mk.get("period") is not None else 0
            except Exception:
                period = 0
            if period != 0:          # match complet uniquement (pas de 1re mi-temps)
                continue
            kind = kind_of(mk.get("matchupId"))
            if kind is None:
                continue
            mtype = str(mk.get("type") or "").lower()
            side = _norm_name(mk.get("side"))
            for p in (mk.get("prices") or []):
                if not isinstance(p, dict):
                    continue
                odds = american_to_decimal(p.get("price"))
                if not odds or odds <= 1.0:
                    continue
                des = _norm_name(p.get("designation"))
                pts = p.get("points")
                try:
                    line = float(pts) if pts is not None else None
                except Exception:
                    line = None
                if kind == "main":
                    if mtype == "moneyline":
                        oc = {"home": "HOME", "draw": "DRAW", "away": "AWAY"}.get(des)
                        if oc:
                            out.append(Quote(match_id, "1X2", None, oc, odds, _BOOK,
                                             self.name, fetched_at=now))
                    elif mtype == "total" and line is not None:
                        oc = {"over": "OVER", "under": "UNDER"}.get(des)
                        if oc:
                            out.append(Quote(match_id, "TOTAL", line, oc, odds, _BOOK,
                                             self.name, fetched_at=now))
                    elif mtype == "spread" and line is not None:
                        oc = {"home": "HOME", "away": "AWAY"}.get(des)
                        if oc:
                            out.append(Quote(match_id, "AH", line, oc, odds, _BOOK,
                                             self.name, fetched_at=now))
                    elif mtype == "team_total" and line is not None and side in ("home", "away"):
                        oc = {"over": "OVER", "under": "UNDER"}.get(des)
                        if oc:
                            mkey = "TEAM_TOTAL_HOME" if side == "home" else "TEAM_TOTAL_AWAY"
                            out.append(Quote(match_id, mkey, line, oc, odds, _BOOK,
                                             self.name, fetched_at=now))
                elif kind == "corners":
                    if mtype == "total" and line is not None:
                        oc = {"over": "OVER", "under": "UNDER"}.get(des)
                        if oc:
                            out.append(Quote(match_id, "CORNERS", line, oc, odds, _BOOK,
                                             self.name, fetched_at=now))
                elif kind == "btts":
                    if mtype == "moneyline":
                        oc = None
                        pid = p.get("participantId")
                        if pid is not None:
                            obj = by_id.get(mk.get("matchupId")) or {}
                            for part in (obj.get("participants") or []):
                                if part.get("id") == pid:
                                    oc = {"yes": "YES", "no": "NO"}.get(_norm_name(part.get("name")))
                                    break
                        if oc:
                            out.append(Quote(match_id, "BTTS", None, oc, odds, _BOOK,
                                             self.name, fetched_at=now))
        return out

    # ---------- point d'entree pipeline ----------
    def fetch_odds(self, match) -> List[Quote]:
        code = str(getattr(match, "league", "") or "")
        lid = self._league_ids().get(code)
        if not lid or not getattr(match, "kickoff_utc", None):
            return []
        matchups = self._json("%s/leagues/%s/matchups?withSpecials=false" % (BASE, lid),
                              "pin_matchups", memo_s=600)
        if not isinstance(matchups, list):
            return []
        main = self._find_matchup(matchups, match)
        if main is None or main.get("id") is None:
            return []
        mid = main.get("id")
        related = self._json("%s/matchups/%s/related" % (BASE, mid),
                             "pin_markets", memo_s=300)
        markets = self._json("%s/matchups/%s/markets/related/straight" % (BASE, mid),
                             "pin_markets", memo_s=300)
        if not isinstance(related, list) or not isinstance(markets, list):
            return []
        return self.quotes_from_payload(match.match_id, mid, related, markets)
