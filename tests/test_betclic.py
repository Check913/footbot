# -*- coding: utf-8 -*-
"""Source Betclic hors-ligne : parsing du JSON SSR ng-state (1X2 uniquement)."""
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.config import Config
from footbot.models import Match
from footbot.normalize import norm_team
from footbot.sources.betclic import (BetclicSource, extract_matches,
                                     normalize_match, parse_dt)

PAYLOAD = {
    "grpc:4130689535": {"response": {"payload": {"matches": [
        {"matchId": "1316", "name": "Crystal Palace - Arsenal",
         "matchDateUtc": "2026-12-27T19:00:00.0000000Z",
         "competition": {"id": "3", "name": "Angl. Premier League",
                         "sport": {"code": "football", "name": "Football"}},
         "market": {"name": "Résultat du match (t. règl)", "mainSelections": [
             {"name": "Crystal Palace", "odds": 7},
             {"name": "Nul", "odds": 5},
             {"name": "Arsenal", "odds": 1.37}]}},
        {"matchId": "9999", "name": "Atlanta Hawks - Charlotte Hornets",
         "matchDateUtc": "2026-12-26T20:30:00.0000000Z",
         "competition": {"id": "5", "name": "NBA",
                         "sport": {"code": "nba", "name": "Basketball"}},
         "market": {"name": "Match Winner", "mainSelections": [
             {"name": "Atlanta Hawks", "odds": 1.8},
             {"name": "Charlotte Hornets", "odds": 2.0}]}},
    ]}}}
}
HTML = ('<html><head><script id="ng-state" type="application/json">'
        + json.dumps(PAYLOAD) + '</script></head><body></body></html>')


class _Log:
    def info(self, *a, **k): pass
    def warning(self, *a, **k): pass
    def error(self, *a, **k): pass
    def debug(self, *a, **k): pass
    def exception(self, *a, **k): pass


class _DB:
    def record_health(self, *a, **k): pass


class _Resp:
    status = 200
    text = HTML


class _Fetcher:
    def __init__(self):
        self.calls = 0

    def get(self, url, *, kind="generic", headers=None, ttl=None,
            respect_robots=None):
        self.calls += 1
        return _Resp()


def _match():
    ko = datetime(2026, 12, 27, 19, 0, tzinfo=timezone.utc)
    return Match(match_id="espn:1", source="espn", kickoff_utc=ko,
                 home="Crystal Palace", away="Arsenal",
                 home_norm=norm_team("Crystal Palace"),
                 away_norm=norm_team("Arsenal"),
                 league="eng.1", league_label="Premier League (ANG)")


def test_parse_dt_handles_7_decimals():
    dt = parse_dt("2026-12-27T19:00:00.0000000Z")
    assert dt == datetime(2026, 12, 27, 19, 0, tzinfo=timezone.utc)
    assert parse_dt("n/a") is None
    assert parse_dt(None) is None


def test_normalize_match_football_only():
    row = normalize_match(PAYLOAD["grpc:4130689535"]["response"]["payload"]["matches"][0])
    assert row is not None
    assert row["home"] == "Crystal Palace" and row["away"] == "Arsenal"
    assert (row["odds_home"], row["odds_draw"], row["odds_away"]) == (7.0, 5.0, 1.37)
    nba = normalize_match(PAYLOAD["grpc:4130689535"]["response"]["payload"]["matches"][1])
    assert nba is None


def test_extract_matches_filters_non_football():
    rows = extract_matches(HTML)
    assert len(rows) == 1
    assert rows[0]["name"] == "Crystal Palace - Arsenal"
    assert extract_matches("") == []
    assert extract_matches("<html></html>") == []


def test_fetch_odds_returns_1x2_quotes():
    src = BetclicSource(Config("absent.json"), _Fetcher(), _DB(), _Log())
    quotes = src.fetch_odds(_match())
    by_outcome = {q.outcome: q for q in quotes}
    assert set(by_outcome) == {"HOME", "DRAW", "AWAY"}
    assert by_outcome["HOME"].decimal_odds == 7.0
    assert by_outcome["DRAW"].decimal_odds == 5.0
    assert by_outcome["AWAY"].decimal_odds == 1.37
    for q in quotes:
        assert q.market_key == "1X2" and q.line is None
        assert q.bookmaker == "Betclic" and q.source == "betclic"
        assert q.match_id == "espn:1"


def test_fetch_odds_no_match_outside_time_window():
    src = BetclicSource(Config("absent.json"), _Fetcher(), _DB(), _Log())
    m = _match()
    m.kickoff_utc = datetime(2026, 12, 27, 23, 30, tzinfo=timezone.utc)
    assert src.fetch_odds(m) == []


def test_fetch_odds_caches_page():
    f = _Fetcher()
    src = BetclicSource(Config("absent.json"), f, _DB(), _Log())
    src.fetch_odds(_match())
    src.fetch_odds(_match())
    assert f.calls == 1
