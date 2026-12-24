# -*- coding: utf-8 -*-
"""Source Presse (news) — veille RSS/Atom des grands medias football.

Ce que les cotes ne disent pas : les titres de presse autour du match.
- flux RSS/Atom publics et syndiques (BBC Sport, The Guardian, ESPN Soccer,
  Sky Sports Football) : 1 GET par flux et par cycle grace au cache TTL
  (http.ttl.news_rss = 15 min), robots.txt respecte par le Fetcher ;
- rattachement des titres aux equipes du match par noms normalises + alias
  (ALIASES de normalize.py), avec protection contre les alias ambigus
  (ex. « Milan » quand l'adversaire est l'Inter) ;
- classement de chaque titre : alerte (blessure, suspension, forfait...),
  positif (retour, feu vert...) ou neutre, avec un mot-cle trace ;
- aucune donnee inventee : un flux vide ou en erreur ne produit rien.

Le resultat alimente la preuve « news » du pipeline et les findings bornes de
l'agent Contexte. C'est un signal QUALITATIF : il ne declenche jamais un pari
a lui seul et n'est pas backtestable (les archives de titres n'existent pas).
"""
import email.utils
import re
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from functools import lru_cache
from typing import Dict, List, Optional, Tuple

from ..models import Match
from ..normalize import ALIASES, norm_team
from .base import SourceAdapter

DEFAULT_FEEDS = [
    {"name": "bbc_sport", "url": "https://feeds.bbci.co.uk/sport/football/rss.xml"},
    {"name": "guardian", "url": "https://www.theguardian.com/football/rss"},
    {"name": "espn_soccer", "url": "https://www.espn.com/espn/rss/soccer/news"},
    {"name": "skysports", "url": "https://www.skysports.com/rss/12040"},
]

# --- lexique presse (EN : les 4 flux sont anglophones) ---------------------
# « dur » : l'issue ne fait aucun doute (forfait, suspension, limogeage...)
ADVERSE_HARD = re.compile(
    r"\b(ruled out(?! for offside)|out for (?:the season|\w+ (?:weeks|months))|"
    r"season[- ]ending|surgery|suspended|suspension|banned|sacked|axed|"
    r"resigns?|resigned|caretaker|ruptured|broken (?:leg|foot|ankle)|"
    r"tore (?:his|her|their) (?:acl|hamstring|calf)|withdrawn from|pulls out)\b",
    re.I)
# « souple » : doute, gene, ambiance (doubt\b : « doubters » n'est pas un doute)
ADVERSE_SOFT = re.compile(
    r"\b(injur\w*|hamstring|ankle|knee|groin|thigh|calf|knock|sidelin\w*|"
    r"doubt(?:ful|s)?|illness|ill|fitness|setback|stretchered|limped off|"
    r"blow|depleted|crisis|unrest|red card|face (?:a )?spell out|"
    r"without (?:captain|striker|defender|keeper|goalkeeper))\b", re.I)
POSITIVE = re.compile(
    r"\b(returns? to (?:training|action|contention|the squad)|"
    r"back in (?:training|contention|the squad)|passed fit|fit again|"
    r"cleared to (?:play|return)|available again|raring to go|"
    r"boost for|injury boost|hands? (?:a )?boost)\b", re.I)
# mots qui annulent un « retour » positif : « delay his return to action »
_NEG_CUE = re.compile(
    r"\b(delay\w*|push\w* back|setback|blow|doubt\w*|ruled out|fears?|"
    r"waiting|hopes?|race|not yet|still)\s*(?:\w+\s+){0,3}$", re.I)

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def _clean(s: str) -> str:
    """Retire le balisage HTML d'un resume RSS et normalise les espaces."""
    return _WS.sub(" ", _TAG.sub(" ", s or "")).strip()


def parse_published(s: str) -> Optional[datetime]:
    """Date RFC 822 (RSS) ou ISO 8601 (Atom) -> datetime UTC, sinon None."""
    s = (s or "").strip()
    if not s:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(s)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
    except (TypeError, ValueError, IndexError):
        pass
    try:
        iso = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def parse_feed(xml_text: str) -> List[dict]:
    """RSS 2.0 (<item>) ou Atom (<entry>) -> [{title, summary, link, published}]."""
    out: List[dict] = []
    if not xml_text:
        return out
    try:
        root = ET.fromstring(xml_text.lstrip("\ufeff").strip())
    except ET.ParseError:
        return out
    for node in root.iter():
        tag = node.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        rec: Dict[str, str] = {}
        for ch in node:
            ctag = ch.tag.split("}")[-1]
            if ctag in ("title", "description", "summary", "pubDate",
                        "published", "updated"):
                rec.setdefault(ctag, _clean(ch.text or ""))
            elif ctag == "link":
                href = (ch.attrib.get("href") or ch.text or "").strip()
                if href:
                    rec.setdefault("link", href)
        if not rec.get("title"):
            continue
        out.append({
            "title": rec.get("title", ""),
            "summary": rec.get("description") or rec.get("summary") or "",
            "link": rec.get("link", ""),
            "published": rec.get("pubDate") or rec.get("published")
            or rec.get("updated") or "",
        })
    return out


def _norm_text(s: str) -> str:
    """Texte libre -> minuscules sans accents ni ponctuation (matching)."""
    s = unicodedata.normalize("NFKD", (s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return _WS.sub(" ", s).strip()


def _aliases_by_team() -> Dict[str, set]:
    rev: Dict[str, set] = {}
    for alias, canonical in ALIASES.items():
        if len(alias) >= 3:
            rev.setdefault(canonical, set()).add(alias)
    return rev


_ALIAS_REV = _aliases_by_team()


@lru_cache(maxsize=1024)
def _pattern_for(canonical: str, other: str = "") -> Optional[re.Pattern]:
    """Regex des noms d'une equipe (canonique + alias), sans les alias qui
    sont deja contenus dans le nom de l'adversaire (ex. « milan » vs Inter)."""
    names = {canonical} | set(_ALIAS_REV.get(canonical, set()))
    other_names = {other} | set(_ALIAS_REV.get(other, set()))
    other_txt = " ".join(sorted(other_names))
    kept = []
    for n in names:
        if not n:
            continue
        if other and n != canonical and (" " + n + " ") in (" " + other_txt + " "):
            continue     # alias ambigu : present aussi chez l'adversaire
        kept.append(n)
    if not kept:
        return None
    kept.sort(key=len, reverse=True)
    return re.compile(r"\b(?:" + "|".join(re.escape(n) for n in kept) + r")\b")


def _positive_match(t: str):
    """POSITIVE sauf si un mot negatif precede de peu (« delay his return »)."""
    for m in POSITIVE.finditer(t or ""):
        prefix = t[max(0, m.start() - 40):m.start()]
        if _NEG_CUE.search(prefix):
            continue
        return m
    return None


def _classify_one(t: str) -> dict:
    m = ADVERSE_HARD.search(t or "")
    if m:
        return {"category": "adverse", "severity": 2, "keyword": m.group(1).lower()}
    m = _positive_match(t)
    if m:
        return {"category": "positive", "severity": 0, "keyword": m.group(1).lower()}
    m = ADVERSE_SOFT.search(t or "")
    if m:
        return {"category": "adverse", "severity": 1, "keyword": m.group(1).lower()}
    return {"category": "neutral", "severity": 0, "keyword": ""}


def classify_text(title: str, summary: str = "") -> dict:
    """Classe un titre (prioritaire) puis son resume : category adverse|
    positive|neutral + severite. Le titre fait foi des qu'il est non neutre."""
    res = _classify_one(title or "")
    if res["category"] != "neutral" or not summary:
        return res
    return _classify_one((title or "") + " " + summary)


def _team_hit(rx: Optional[re.Pattern], text: str) -> bool:
    return bool(rx and rx.search(text))


class NewsSource(SourceAdapter):
    name = "news"
    priority = 45

    def feeds(self) -> List[dict]:
        cfg_feeds = self.cfg.get("sources.news.feeds", DEFAULT_FEEDS)
        out = []
        for f in cfg_feeds or []:
            if isinstance(f, dict) and f.get("url"):
                out.append({"name": str(f.get("name") or "news"),
                            "url": str(f["url"])})
        return out

    def _all_items(self) -> List[dict]:
        """Tous les titres des flux (cache TTL cote Fetcher). Un flux KO
        n'empeche pas les autres ; aucun flux OK -> liste vide."""
        items: List[dict] = []
        ok = 0
        for f in self.feeds():
            try:
                res = self.fetch.get(f["url"], kind="news_rss",
                                     respect_robots=True)
            except Exception as e:
                self.log.debug("news flux %s : %r", f["name"], e)
                res = None
            if res is None or getattr(res, "status", 0) != 200:
                self._fail(f"flux {f['name']} inaccessible")
                continue
            parsed = parse_feed(getattr(res, "text", "") or "")
            if not parsed:
                self._fail(f"flux {f['name']} illisible")
                continue
            ok += 1
            for p in parsed:
                p["source"] = f["name"]
                items.append(p)
        if ok:
            self._ok()
        return items

    def fetch_news(self, match: Match) -> Optional[dict]:
        """Titres rattaches au match : {'home': [...], 'away': [...],
        'both': [...], 'counts': {...}} ou None si rien de pertinent."""
        items = self._all_items()
        if not items:
            return None
        home_norm = match.home_norm or norm_team(match.home)
        away_norm = match.away_norm or norm_team(match.away)
        rx_home = _pattern_for(home_norm, away_norm)
        rx_away = _pattern_for(away_norm, home_norm)
        if rx_home is None and rx_away is None:
            return None
        max_items = int(self.cfg.get("sources.news.max_items", 6) or 6)
        max_age = float(self.cfg.get("sources.news.max_age_days", 10) or 10)
        now = datetime.now(timezone.utc)
        out: Dict[str, list] = {"home": [], "away": [], "both": []}
        seen = set()
        for it in items:
            title = it.get("title") or ""
            key = _norm_text(title)
            if not key or key in seen:
                continue
            txt = _norm_text(title + " " + (it.get("summary") or ""))
            in_home = _team_hit(rx_home, txt)
            in_away = _team_hit(rx_away, txt)
            if not (in_home or in_away):
                continue
            pub = parse_published(it.get("published") or "")
            if pub is not None and (now - pub).total_seconds() > max_age * 86400:
                continue
            seen.add(key)
            title_txt = _norm_text(title)
            in_title = _team_hit(rx_home, title_txt) or _team_hit(rx_away, title_txt)
            cls = classify_text(title, it.get("summary") or "")
            row = {
                "title": title[:180],
                "source": it.get("source", "news"),
                "published": pub.isoformat() if pub else None,
                "link": (it.get("link") or "")[:300],
                "category": cls["category"],
                "severity": cls["severity"],
                "keyword": cls["keyword"],
                "in_title": bool(in_title),
            }
            bucket = "both" if (in_home and in_away) else \
                ("home" if in_home else "away")
            out[bucket].append(row)
        # tri : alertes d'abord, puis positives, puis recentes ; plafond par lot
        order = {"adverse": 0, "positive": 1, "neutral": 2}
        for b in out:
            # tri stable : alertes d'abord, puis positives, puis neutres
            out[b].sort(key=lambda r: (order.get(r["category"], 3),
                                       -r["severity"]))
            cap = max_items if b != "both" else min(max_items, 4)
            out[b] = out[b][:cap]
        total = sum(len(v) for v in out.values())
        if total == 0:
            return None
        out["counts"] = {
            "total": total,
            "home_adverse": sum(1 for r in out["home"]
                                if r["category"] == "adverse"),
            "away_adverse": sum(1 for r in out["away"]
                                if r["category"] == "adverse"),
            "home_positive": sum(1 for r in out["home"]
                                 if r["category"] == "positive"),
            "away_positive": sum(1 for r in out["away"]
                                 if r["category"] == "positive"),
        }
        out["generated"] = now.isoformat()
        return out
