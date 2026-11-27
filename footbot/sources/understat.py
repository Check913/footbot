# -*- coding: utf-8 -*-
"""Source Understat — xG par match pour les 5 grands championnats (+ RFPL).
Plateforme « discrète » mais dont les données xG n'existent AUCUNE part ailleurs
au même niveau de détail. La page ligue embarque un JSON (datesData) avec, pour
chaque match joué : xG domicile/extérieur et buts -> alimente team_stats en
xg_for/xg_against, i.e. le cœur du blend xG du moteur (xg_weight=0.65).
Dégradation gracieuse : le site sert une page d'erreur à certains clients/IP ;
l'adapteur n'écrit alors RIEN (aucune donnée fabriquée)."""
import json
import re
from datetime import date, datetime, timezone
from typing import Dict, List, Optional, Tuple

from ..models import Match, MatchStats
from ..normalize import norm_team
from .base import SourceAdapter

BASE = "https://understat.com"

# codes Understat -> libellés internes
LEAGUES = {
    "EPL": "Premier League (ANG)",
    "La_liga": "La Liga (ESP)",
    "Bundesliga": "Bundesliga (ALL)",
    "Serie_A": "Serie A (ITA)",
    "Ligue_1": "Ligue 1 (FRA)",
}


def extract_json_var(html: str, var: str):
    """Extrait JSON.parse('...') d'une page Understat (échappements \\xNN inclus)."""
    m = re.search(r"var\s+" + re.escape(var) + r"\s*=\s*JSON\.parse\('(.+?)'\);",
                  html, re.S)
    if not m:
        return None
    raw = m.group(1)
    raw = re.sub(r"\\x([0-9a-fA-F]{2})", lambda mm: chr(int(mm.group(1), 16)), raw)
    try:
        return json.loads(raw)
    except Exception:
        return None


def parse_matches(dates_data) -> List[dict]:
    """datesData -> [{datetime_utc, home, away, xg_home, xg_away, hg, ag, played}]"""
    out: List[dict] = []
    if not isinstance(dates_data, list):
        return out
    for d in dates_data:
        try:
            ko = datetime.strptime(d.get("datetime", ""), "%Y-%m-%d %H:%M:%S") \
                .replace(tzinfo=timezone.utc)
            h, a = d.get("h") or {}, d.get("a") or {}
            home, away = (h.get("title") or "").strip(), (a.get("title") or "").strip()
            if not home or not away:
                continue
            played = bool(d.get("isResult"))
            out.append({
                "datetime_utc": ko,
                "home": home, "away": away,
                "home_norm": norm_team(home), "away_norm": norm_team(away),
                "xg_home": _f(h.get("xG")), "xg_away": _f(a.get("xG")),
                "hg": _f(h.get("goals")), "ag": _f(a.get("goals")),
                "played": played, "sid": str(d.get("id") or ""),
            })
        except Exception:
            continue
    return out


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


class UnderstatSource(SourceAdapter):
    name = "understat"
    priority = 35

    # ---------- cache pages ligues ----------
    def _league_matches(self, code: str, season: int) -> List[dict]:
        res = self.fetch.get(f"{BASE}/league/{code}/{season}", kind="understat_league",
                             respect_robots=True)
        if res is None or res.status != 200:
            self._fail(f"page {code} inaccessible")
            return []
        data = extract_json_var(res.text, "datesData")
        ms = parse_matches(data) if data else []
        if not ms:
            self._fail(f"datesData absent ({code})")
            return []
        self._ok()
        return ms

    # ---------- découverture (croisement horaires avec ESPN/fdata) ----------
    def fetch_day_matches(self, d: date) -> list:
        season = d.year if d.month >= 7 else d.year - 1
        leagues = self.cfg.get("sources.understat.leagues", list(LEAGUES.keys()))
        out = []
        for code in leagues:
            for m in self._league_matches(code, season):
                if m["datetime_utc"].date() == d:
                    out.append(Match(
                        match_id=f"understat:{code}:{m['sid']}" if m["sid"]
                        else f"understat:{code}:{m['datetime_utc'].isoformat()}",
                        source=self.name, kickoff_utc=m["datetime_utc"],
                        home=m["home"], away=m["away"],
                        home_norm=m["home_norm"], away_norm=m["away_norm"],
                        league=f"understat:{code}", league_label=LEAGUES.get(code, code),
                        alt_ids={self.name: m["sid"] or code}))
        return out

    # ---------- historique xG (la vraie valeur) ----------
    def collect_history(self, today: date) -> Dict[str, List[MatchStats]]:
        """Historique de la saison en cours par équipe (xG + buts). Une seule
        requête par ligue (TTL cache 12h côté fetcher)."""
        season = today.year if today.month >= 7 else today.year - 1
        leagues = self.cfg.get("sources.understat.leagues", list(LEAGUES.keys()))
        out: Dict[str, List[MatchStats]] = {}
        total = 0
        for code in leagues:
            ms = [m for m in self._league_matches(code, season) if m["played"]]
            for m in ms:
                d_iso = m["datetime_utc"].date().isoformat()
                for side in ("home", "away"):
                    opp = "away" if side == "home" else "home"
                    gf = m[f"hg"] if side == "home" else m["ag"]
                    ga = m["ag"] if side == "home" else m[f"hg"]
                    xg = m[f"xg_{side}"]
                    xga = m[f"xg_{opp}"]
                    if gf is None or ga is None:
                        continue
                    out.setdefault(m[f"{side}_norm"], []).append(MatchStats(
                        date=d_iso, league=f"understat:{code}",
                        opponent_norm=m[f"{opp}_norm"],
                        is_home=(side == "home"),
                        goals_for=gf, goals_against=ga,
                        xg_for=xg, xg_against=xga))
                total += 1
        if total:
            self.log.info("Understat : %d matchs xG (%d équipes)", total, len(out))
        return out
