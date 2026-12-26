# -*- coding: utf-8 -*-
"""Source Betclic (page publique football, JSON ng-state en SSR) — cotes 1X2 reelles.

La page https://www.betclic.fr/football embarque un
``<script id="ng-state" type="application/json">`` contenant le payload SSR
(``grpc:<id> -> response -> payload -> matches``). Chaque match football porte :

- ``name`` : "Domicile - Exterieur" ;
- ``matchDateUtc`` : ISO a 7 decimales (ex. 2026-12-27T19:00:00.0000000Z) ;
- ``competition.name`` / ``competition.sport.code`` ("football") ;
- ``market.mainSelections`` : [domicile, "Nul", exterieur] avec ``odds``
  decimales.

La page lissee n'expose QUE le 1X2 (les autres marches sont charges a la
demande par le front) : aucune cote n'est inventee. Un match introuvable, un
sport non-football, un marche incomplet ou une page non conforme ne produit
rien. robots.txt de betclic.fr n'interdit que les URL avec query string
(``Disallow: /*?*``) -> la page propre est autorisee.
"""
import json
import re
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

from ..models import Quote
from ..normalize import norm_team, similar
from .base import SourceAdapter

PAGE = "https://www.betclic.fr/football"
_BOOK = "Betclic"
_SPORT = "football"

_SCRIPT_RE = re.compile(
    r'<script[^>]*id="ng-state"[^>]*>(.*?)</script>', re.S | re.I)
_DT_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(?:Z|([+-]\d{2}:\d{2}))?$")
_DRAW_NAMES = {"nul", "draw", "match nul", "x"}


def parse_dt(raw) -> Optional[datetime]:
    """ISO Betclic (7 decimales, suffixe Z) -> datetime UTC. None si invalide."""
    s = str(raw or "").strip()
    if not s:
        return None
    m = _DT_RE.match(s)
    if not m:
        return None
    base, frac, tz = m.group(1), m.group(2) or "", m.group(3) or "+00:00"
    frac = (frac + "000000")[:6]
    try:
        dt = datetime.fromisoformat(f"{base}.{frac}{tz}")
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _find_payload(obj) -> Optional[dict]:
    """Premier dict {response: {payload: {matches: [...]}}} du ng-state."""
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            resp = cur.get("response")
            if isinstance(resp, dict):
                pl = resp.get("payload")
                if isinstance(pl, dict) and isinstance(pl.get("matches"), list):
                    return pl
            for v in cur.values():
                if isinstance(v, (dict, list)):
                    stack.append(v)
        elif isinstance(cur, list):
            for v in cur:
                if isinstance(v, (dict, list)):
                    stack.append(v)
    return None


def _to_odds(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 1.0 else None


def normalize_match(entry: dict) -> Optional[Dict]:
    """Entree brute Betclic -> dict normalise (None si non-football / pas 1X2)."""
    if not isinstance(entry, dict):
        return None
    comp = entry.get("competition") or {}
    sport = str(((comp.get("sport") or {}).get("code")) or "").lower()
    if sport != _SPORT:
        return None
    ko = parse_dt(entry.get("matchDateUtc"))
    if ko is None:
        return None
    sel = ((entry.get("market") or {}).get("mainSelections")) or []
    draw = None
    sides = []
    for s in sel:
        if not isinstance(s, dict):
            continue
        nm = str(s.get("name") or "").strip()
        if not nm:
            continue
        if nm.lower() in _DRAW_NAMES:
            draw = s
        else:
            sides.append(s)
    if draw is None or len(sides) != 2:
        return None
    home, away = sides[0], sides[1]
    oh, od, oa = _to_odds(home.get("odds")), _to_odds(draw.get("odds")), _to_odds(away.get("odds"))
    if not (oh and od and oa):
        return None
    return {
        "home": str(home.get("name") or "").strip(),
        "away": str(away.get("name") or "").strip(),
        "kickoff_utc": ko,
        "competition": str(comp.get("name") or ""),
        "odds_home": oh, "odds_draw": od, "odds_away": oa,
        "betclic_id": str(entry.get("matchId") or entry.get("id") or ""),
        "name": str(entry.get("name") or ""),
    }


def extract_matches(page_html: str) -> List[Dict]:
    """Liste normalisee des matchs football (1X2) presents dans la page."""
    if not page_html:
        return []
    m = _SCRIPT_RE.search(page_html)
    if not m:
        return []
    try:
        js = json.loads(m.group(1))
    except Exception:
        return []
    payload = _find_payload(js)
    if payload is None:
        return []
    out: List[Dict] = []
    for e in payload.get("matches") or []:
        row = normalize_match(e)
        if row is not None:
            out.append(row)
    return out


class BetclicSource(SourceAdapter):
    """Cotes 1X2 Betclic (page publique football) pour les matchs du pipeline."""

    name = "betclic"
    priority = 16

    def __init__(self, cfg, fetcher, db, log):
        super().__init__(cfg, fetcher, db, log)
        self._memo_exp = 0.0
        self._memo_rows: List[Dict] = []

    # ---------- transport ----------
    def _page_matches(self) -> List[Dict]:
        now = time.time()
        if self._memo_rows and now < self._memo_exp:
            return self._memo_rows
        ttl = float(self.cfg.get("http.ttl.betclic_page", 600) or 600)
        headers = {"Accept": "text/html,application/xhtml+xml",
                   "Accept-Language": "fr-FR,fr;q=0.9"}
        res = self.fetch.get(PAGE, kind="betclic_page", headers=headers)
        if res is None:
            self._fail("reseau")
            return []
        if res.status != 200 or not res.text:
            self._fail("http %s" % getattr(res, "status", "?"))
            return []
        rows = extract_matches(res.text)
        if not rows:
            self._fail("parse")
            return []
        self._ok()
        self._memo_rows = rows
        self._memo_exp = now + ttl
        return rows

    # ---------- appariement ----------
    def _find_row(self, rows: List[Dict], match) -> Optional[Dict]:
        ko = getattr(match, "kickoff_utc", None)
        if ko is None:
            return None
        if ko.tzinfo is None:
            ko = ko.replace(tzinfo=timezone.utc)
        h_norm = match.home_norm or norm_team(match.home)
        a_norm = match.away_norm or norm_team(match.away)
        best, best_score = None, 0.0
        for row in rows:
            rko = row.get("kickoff_utc")
            if rko is None:
                continue
            dt = abs((rko - ko).total_seconds()) / 60.0
            if dt > 90:
                continue
            hn, an = norm_team(row["home"]), norm_team(row["away"])
            sh = 1.0 if hn == h_norm else similar(hn, h_norm)
            sa = 1.0 if an == a_norm else similar(an, a_norm)
            if min(sh, sa) < 0.86:
                continue
            score = (sh + sa) - dt / 600.0
            if score > best_score:
                best, best_score = row, score
        return best

    # ---------- point d'entree pipeline ----------
    def fetch_odds(self, match) -> List[Quote]:
        rows = self._page_matches()
        if not rows:
            return []
        row = self._find_row(rows, match)
        if row is None:
            return []
        now = datetime.now(timezone.utc)
        out: List[Quote] = []
        for outcome, key in (("HOME", "odds_home"), ("DRAW", "odds_draw"),
                             ("AWAY", "odds_away")):
            odds = row.get(key)
            if odds and odds > 1.0:
                out.append(Quote(match.match_id, "1X2", None, outcome,
                                 float(odds), _BOOK, self.name, fetched_at=now))
        return out
