# -*- coding: utf-8 -*-
"""Tests de la source Presse (news) : parsing RSS/Atom, dates, classement
des titres, rattachement aux equipes (alias + ambiguites), plafonds,
degradation propre, findings de l'agent Contexte et cablage config/routeur.
Aucun reseau : fetcher et DB simules."""
import copy
import email.utils
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.agents.context import ContextAgent
from footbot.config import Config, DEFAULTS
from footbot.models import Match
from footbot.sources.base import SourceRouter
from footbot.sources.news import (NewsSource, classify_text, parse_feed,
                                  parse_published)
from footbot.sources.understat import LEAGUES as UNDERSTAT_LEAGUES

LOG = logging.getLogger("test_news")


def _rfc822(dt: datetime) -> str:
    return email.utils.format_datetime(dt, usegmt=True)


RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Foot</title>
<item><title>Man Utd dealt injury blow as keeper ruled out</title>
<description>&lt;p&gt;The &lt;b&gt;Manchester United&lt;/b&gt; keeper faces surgery.&lt;/p&gt;</description>
<link>https://example.test/a</link><pubDate>{d1}</pubDate></item>
<item><title>Arsenal sweat on Saka fitness ahead of busy week</title>
<description>Arteta says the winger is a doubt with a hamstring issue.</description>
<link>https://example.test/b</link><pubDate>{d2}</pubDate></item>
<item><title>Arsenal star Saka doubt for Man Utd trip</title>
<description>Preview of the weekend clash.</description>
<link>https://example.test/c</link><pubDate>{d3}</pubDate></item>
<item><title>Chelsea eye January move for striker</title>
<description>Unrelated to the match.</description>
<link>https://example.test/d</link><pubDate>{d4}</pubDate></item>
<item><title>Inter Milan complete signing of midfielder</title>
<description>Serie A transfer news.</description>
<link>https://example.test/e</link><pubDate>{d5}</pubDate></item>
</channel></rss>"""

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Saka returns to training in boost for Arsenal</title>
<summary>Good news for the Gunners.</summary>
<link href="https://example.test/atom1"/>
<updated>2026-12-23T10:00:00Z</updated></entry>
</feed>"""


def _rss_text(now=None, stale=False):
    now = now or datetime.now(timezone.utc)
    day = timedelta(days=-30) if stale else timedelta(hours=-2)
    return RSS.format(
        d1=_rfc822(now + day), d2=_rfc822(now + day),
        d3=_rfc822(now + day), d4=_rfc822(now + day),
        d5=_rfc822(now + day))


class FakeDB:
    def __init__(self):
        self.health = []

    def record_health(self, source, ok, err=""):
        self.health.append((source, ok, err))


class FakeFetch:
    def __init__(self, body=RSS, status=200):
        self.body = body
        self.status = status
        self.calls = []

    def get(self, url, kind="generic", respect_robots=None, headers=None, ttl=None):
        self.calls.append(url)
        if self.body is None:
            return None
        return SimpleNamespace(status=self.status, text=self.body, url=url)


class DictCfg:
    def __init__(self, d):
        self.d = d

    def get(self, path, default=None):
        cur = self.d
        for p in path.split("."):
            if not isinstance(cur, dict) or p not in cur:
                return default
            cur = cur[p]
        return cur


def _cfg(feeds=None):
    d = copy.deepcopy(DEFAULTS)
    if feeds is not None:
        d["sources"]["news"]["feeds"] = feeds
    return DictCfg(d)


def _match(home="Manchester United", away="Arsenal", mid="m-news"):
    from footbot.normalize import norm_team
    return Match(match_id=mid, source="fdata", kickoff_utc=None,
                 home=home, away=away, home_norm=norm_team(home),
                 away_norm=norm_team(away), league="E0")


_UNSET = object()


def _news_source(body=_UNSET, status=200):
    body = _rss_text() if body is _UNSET else body
    f = FakeFetch(body=body, status=status)
    db = FakeDB()
    src = NewsSource(_cfg([{"name": "fake", "url": "https://feed.test/rss"}]), f, db, LOG)
    return src, f, db


# ---------------- parsing ----------------
def test_parse_feed_rss_and_atom():
    items = parse_feed(_rss_text())
    assert len(items) == 5
    first = items[0]
    assert first["title"].startswith("Man Utd dealt injury blow")
    assert "<" not in first["summary"] and "Manchester United" in first["summary"]
    assert first["link"] == "https://example.test/a"
    assert first["published"]
    atom = parse_feed(ATOM)
    assert len(atom) == 1
    assert "returns to training" in atom[0]["title"].lower()
    assert atom[0]["link"] == "https://example.test/atom1"
    assert parse_feed("<pas du xml") == []
    assert parse_feed("") == []


def test_parse_published_formats():
    dt = parse_published("Thu, 24 Dec 2026 12:59:24 GMT")
    assert dt is not None and dt.year == 2026 and dt.tzinfo is not None
    iso = parse_published("2026-12-23T10:00:00Z")
    assert iso is not None and iso.hour == 10
    assert parse_published("n'importe quoi") is None
    assert parse_published("") is None


# ---------------- classement lexique ----------------
def test_classify_text_categories():
    hard = classify_text("Arsenal star ruled out for the season")
    assert hard["category"] == "adverse" and hard["severity"] == 2
    soft = classify_text("Saka a doubt with a hamstring injury")
    assert soft["category"] == "adverse" and soft["severity"] == 1
    pos = classify_text("Saka returns to training ahead of the derby")
    assert pos["category"] == "positive"
    neu = classify_text("Arsenal win the derby with late goal")
    assert neu["category"] == "neutral" and neu["keyword"] == ""


def test_classify_regressions_real_headlines():
    # « ruled out for offside » n'est pas une blessure
    off = classify_text("'We could have done better' - Alonso on Chelsea defeat by Villa",
                        "goals from Welbeck and Joao Pedro were both ruled out for offside")
    assert off["category"] == "neutral"
    # « delay his return to action » n'est pas une bonne nouvelle
    d = classify_text("Sunderland's Brobbey suffers 'significant' injury setback",
                      "a new injury that will delay his return to action")
    assert d["category"] == "adverse" and d["severity"] == 1
    # « doubters » n'est pas un doute
    n = classify_text("Napoli embroiled in blame game as owner refuses to mince words",
                      "fans accusing their owner, doubters and critics everywhere")
    assert n["category"] == "neutral"
    # le titre non neutre fait foi sur le resume
    p = classify_text("Saka returns to training in boost for Arsenal",
                      "after a hamstring injury")
    assert p["category"] == "positive"


# ---------------- rattachement equipes ----------------
def test_fetch_news_buckets_aliases_and_counts():
    src, f, db = _news_source()
    m = _match()
    out = src.fetch_news(m)
    assert out is not None
    assert [r["category"] for r in out["home"]] == ["adverse"]
    assert out["home"][0]["severity"] == 2
    assert out["away"] and out["away"][0]["category"] == "adverse"
    assert out["both"] and "Man Utd" in out["both"][0]["title"]
    assert out["counts"]["total"] == 3
    assert out["counts"]["home_adverse"] == 1
    assert out["counts"]["away_adverse"] == 1
    # le titre Chelsea (hors match) n'apparait nulle part
    titles = [r["title"] for b in ("home", "away", "both") for r in out[b]]
    assert not any("Chelsea" in t for t in titles)
    # un seul GET par flux (cache TTL gere par le Fetcher)
    assert f.calls == ["https://feed.test/rss"]


def test_alias_ambiguity_milan_vs_inter():
    src, f, db = _news_source()
    m = _match(home="AC Milan", away="Inter", mid="m-milan")
    out = src.fetch_news(m)
    assert out is not None
    # « Inter Milan » ne doit PAS etre attribue a l'AC Milan
    assert out["home"] == []
    assert len(out["away"]) == 1 and "Inter Milan" in out["away"][0]["title"]
    assert out["both"] == []


def test_fetch_news_stale_items_filtered():
    src, f, db = _news_source(body=_rss_text(stale=True))
    assert src.fetch_news(_match()) is None


def test_fetch_news_graceful_when_feed_down():
    src, f, db = _news_source(body=None)
    assert src.fetch_news(_match()) is None
    assert db.health and all(ok is False for _, ok, _ in db.health)
    src2, f2, db2 = _news_source(status=503)
    assert src2.fetch_news(_match()) is None


def test_fetch_news_max_items_cap():
    now = datetime.now(timezone.utc)
    many = "".join(
        '<item><title>Arsenal injury update number %d</title>'
        '<description>Arsenal sweat on fitness.</description>'
        '<link>https://x/%d</link><pubDate>%s</pubDate></item>'
        % (i, i, _rfc822(now - timedelta(hours=1))) for i in range(12))
    xml = '<?xml version="1.0"?><rss><channel>%s</channel></rss>' % many
    src, f, db = _news_source(body=xml)
    out = src.fetch_news(_match())
    assert out is not None and len(out["away"]) == 6      # max_items par defaut
    # regle : alertes d'abord (toutes le sont ici) -> ok


# ---------------- routeur ----------------
def test_router_news_returns_data_and_source():
    src, f, db = _news_source()
    router = SourceRouter([src], LOG)
    data, name = router.news(_match())
    assert name == "news" and data and data["counts"]["total"] == 3


# ---------------- agent Contexte ----------------
def _agent():
    return ContextAgent(cfg=None, db=None, log=LOG, memory=None)


def _rec(outcome="HOME", market="1X2"):
    return SimpleNamespace(outcome=outcome, market_key=market,
                           match_id="m-news", edge=0.1, ev=0.1, confidence=0.6)


def test_context_agent_news_findings():
    src, f, db = _news_source()
    m = _match()
    news = src.fetch_news(m)
    ag = _agent()
    # pari HOME (Man Utd) : alerte dure sur l'equipe soutenue -> against
    fs = ag._news_findings(m, _rec("HOME"), {"news": news})
    against = [x for x in fs if x.stance == "against"]
    assert against and against[0].kind == "news"
    assert "Manchester United" in against[0].claim
    assert 0.05 <= against[0].weight <= 0.60
    # pari AWAY (Arsenal) : doute sur Arsenal (against) + forfait adverse cote Man Utd (for)
    fs = ag._news_findings(m, _rec("AWAY"), {"news": news})
    stances = sorted(x.stance for x in fs)
    assert "against" in stances and "for" in stances
    # aucun pari de cote (DRAW) ou pas de news -> aucun finding
    assert ag._news_findings(m, _rec("DRAW"), {"news": news}) == []
    assert ag._news_findings(m, _rec("HOME"), {}) == []


def test_summary_only_mention_does_not_create_finding():
    now = datetime.now(timezone.utc)
    xml = ("<?xml version=\"1.0\"?><rss><channel><item>"
           "<title>Gossip column: big moves ahead</title>"
           "<description>Arsenal are monitoring a striker ruled out for the season.</description>"
           "<link>https://x/g</link><pubDate>%s</pubDate></item>"
           "</channel></rss>" % _rfc822(now - timedelta(hours=1)))
    src, f, db = _news_source(body=xml)
    m = _match()
    out = src.fetch_news(m)
    assert out is not None and len(out["away"]) == 1
    assert out["away"][0]["in_title"] is False
    fs = _agent()._news_findings(m, _rec("AWAY"), {"news": out})
    assert fs == []


def test_context_agent_news_positive_and_bounds():
    news = {"home": [{"title": "Saka returns to training in boost for Arsenal",
                      "category": "positive", "severity": 0, "keyword": "returns to training"}],
            "away": [], "both": []}
    m = _match(home="Arsenal", away="Chelsea")
    fs = _agent()._news_findings(m, _rec("HOME"), {"news": news})
    assert len(fs) == 1 and fs[0].stance == "for" and fs[0].weight <= 0.20
    # 5 alertes dures -> poids plafonne (jamais un rejet dur)
    news = {"home": [{"title": "x ruled out", "category": "adverse", "severity": 2}
                     for _ in range(5)], "away": [], "both": []}
    fs = _agent()._news_findings(m, _rec("HOME"), {"news": news})
    assert fs and fs[0].weight <= 0.60 and not (fs[0].data or {}).get("hard")


# ---------------- config / cablage ----------------
def test_config_defaults_news_and_understat_codes(tmp_path):
    cpath = tmp_path / "c.json"
    cpath.write_text("{}", encoding="utf-8")
    cfg = Config(path=str(cpath))
    assert cfg.get("sources.news.enabled") is True
    feeds = cfg.get("sources.news.feeds")
    assert len(feeds) == 4 and all(f.get("url", "").startswith("https://") for f in feeds)
    assert cfg.get("http.ttl.news_rss") == 900
    assert cfg.get("schedule.news_window_hours") == 48
    leagues = cfg.get("sources.understat.leagues")
    assert leagues == ["EPL", "La_liga", "Bundesliga", "Serie_A", "Ligue_1"]
    assert all(code in UNDERSTAT_LEAGUES for code in leagues)
