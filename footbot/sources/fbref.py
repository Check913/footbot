# -*- coding: utf-8 -*-
"""Source FBref (fbref.com, données StatsBomb) — xG par match des 5 grands
championnats. La page « Scores & Fixtures » embarque les colonnes home_xg /
away_xg ; l'historique alimente team_stats en xg_for/xg_against (blend xG du
moteur, xg_weight=0.65) en complément d'Understat -> double source xG.
Dégradation gracieuse : FBref peut renvoyer 403 selon l'IP ; l'adapteur n'écrit
alors RIEN. Tables souvent en commentaires HTML -> on les « décommente » avant
parsing, avec validation stricte (>= seuil de matchs) sinon rien."""
import re
from datetime import date, datetime, timezone
from typing import Dict, List, Optional

from ..models import MatchStats
from ..normalize import norm_team
from .base import SourceAdapter

BASE = "https://fbref.com"

# comps FBref -> libellés internes (saisons européennes août->mai)
COMPS = {
    "9": "Premier League (ANG)",
    "12": "La Liga (ESP)",
    "20": "Bundesliga (ALL)",
    "21": "Serie A (ITA)",
    "13": "Ligue 1 (FRA)",
}

TR_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
TD_RE = re.compile(r"<t[dh][^>]*?data-stat=\"([a-z0-9_]+)\"[^>]*>(.*?)</t[dh]>", re.S)
TAG_RE = re.compile(r"<[^>]+>")
SCORE_RE = re.compile(r"(\d+)\s*[–—-]\s*(\d+)")


def _f(x):
    try:
        return float(str(x).strip())
    except (TypeError, ValueError):
        return None


def _clean(s: str) -> str:
    s = TAG_RE.sub("", s or "")
    for ent, ch in (("&amp;", "&"), ("&#13;", ""), ("\u2013", "-")):
        s = s.replace(ent, ch)
    return s.strip()


def parse_schedule(html: str, comp: str) -> List[dict]:
    out: List[dict] = []
    for tr in TR_RE.finditer(html or ""):
        cells = {k: _clean(v) for k, v in TD_RE.findall(tr.group(1))}
        d = (cells.get("date") or "")[:10]
        h, a = cells.get("home_team") or "", cells.get("away_team") or ""
        if not (d and h and a):
            continue
        try:
            ko = datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except Exception:
            continue
        hg = ag = None
        m = SCORE_RE.search(cells.get("score") or "")
        if m:
            hg, ag = float(m.group(1)), float(m.group(2))
        out.append({
            "ko": ko, "home": h, "away": a,
            "home_norm": norm_team(h), "away_norm": norm_team(a),
            "xg_home": _f(cells.get("home_xg")), "xg_away": _f(cells.get("away_xg")),
            "hg": hg, "ag": ag,
            "played": hg is not None and ag is not None,
            "comp": comp,
        })
    return out


class FbrefSource(SourceAdapter):
    name = "fbref"
    priority = 34

    def _schedule_rows(self, comp: str, season_str: str) -> List[dict]:
        url = f"{BASE}/en/comps/{comp}/{season_str}/schedule/"
        res = self.fetch.get(url, kind="fbref_sched", respect_robots=True)
        if res is None or res.status != 200:
            self._fail(f"schedule {comp} ({res.status if res else 'no-resp'})")
            return []
        html = (res.text or "").replace("<!--", "").replace("-->", "")
        rows = parse_schedule(html, comp)
        if len(rows) < 20:  # validation stricte : une vraie saison en a 200+
            self._fail(f"schedule {comp} : {len(rows)} lignes seulement")
            return []
        self._ok()
        return rows

    def collect_history(self, today: date) -> Dict[str, List[MatchStats]]:
        """Historique de la saison en cours par équipe (xG + buts). Une requête
        par ligue (TTL cache 12h côté fetcher)."""
        y = today.year if today.month >= 7 else today.year - 1
        season_str = f"{y}-{y + 1}"
        comps = self.cfg.get("sources.fbref.comps", list(COMPS.keys()))
        out: Dict[str, List[MatchStats]] = {}
        total = 0
        for comp in comps:
            for m in self._schedule_rows(str(comp), season_str):
                if not m["played"]:
                    continue
                d_iso = m["ko"].date().isoformat()
                for side in ("home", "away"):
                    opp = "away" if side == "home" else "home"
                    gf = m["hg"] if side == "home" else m["ag"]
                    ga = m["ag"] if side == "home" else m["hg"]
                    xg = m[f"xg_{side}"]
                    xga = m[f"xg_{opp}"]
                    if gf is None or ga is None:
                        continue
                    out.setdefault(m[f"{side}_norm"], []).append(MatchStats(
                        date=d_iso, league=f"fbref:{comp}",
                        opponent_norm=m[f"{opp}_norm"],
                        is_home=(side == "home"),
                        goals_for=gf, goals_against=ga,
                        xg_for=xg, xg_against=xga))
                total += 1
        if total:
            self.log.info("FBref : %d matchs xG (%d équipes)", total, len(out))
        return out
