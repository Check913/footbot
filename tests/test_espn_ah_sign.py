# -*- coding: utf-8 -*-
"""Regression ESPN : la ligne pointSpread de CHAQUE equipe est stockee telle
quelle (home=+0.5, away=-0.5). L'ancien code inversait la ligne AWAY, ce qui
rattachait les cotes DraftKings a la mauvaise ligne de handicap (valeurs
fantomes). Cas reel verifie live le 26/12/2026 sur eng.2 (id 401879676)."""
import logging
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.config import Config
from footbot.models import Match
from footbot.sources.espn import EspnSource


class _Res:
    def __init__(self, payload):
        self._p = payload

    def json(self):
        return self._p


class _FetchStub:
    def __init__(self, payload):
        self.payload = payload
        self.urls = []

    def get(self, url, kind=None, respect_robots=True):
        self.urls.append(url)
        return _Res(self.payload)


PAYLOAD = {
    "events": [{
        "id": "401879676",
        "date": "2026-12-26T15:00:00Z",
        "competitions": [{
            "odds": [{
                "provider": {"name": "DraftKings"},
                "moneyline": {
                    "home": {"moneyLine": 165},
                    "draw": {"moneyLine": 220},
                    "away": {"moneyLine": 155},
                },
                "overUnder": 2.5,
                "total": {
                    "over": {"close": {"line": "o2.5", "odds": "-115"}},
                    "under": {"close": {"line": "u2.5", "odds": "-105"}},
                },
                "pointSpread": {
                    "home": {"close": {"line": "+0.5", "odds": "-110"}},
                    "away": {"close": {"line": "-0.5", "odds": "-110"}},
                },
            }],
        }],
    }],
}


def _match():
    return Match(match_id="espn:401879676", source="espn",
                 kickoff_utc=datetime(2026, 12, 26, 15, 0, tzinfo=timezone.utc),
                 home="Home FC", away="Away FC", league="eng.2",
                 league_label="Championship (ANG)",
                 alt_ids={"espn": "401879676", "espn_slug": "eng.2"})


def _quotes():
    fetch = _FetchStub(PAYLOAD)
    src = EspnSource(Config("absent.json"), fetch, db=None,
                     log=logging.getLogger("test"))
    quotes = src.fetch_odds(_match())
    assert fetch.urls and "eng.2/scoreboard" in fetch.urls[0]
    return quotes


def test_espn_ah_lines_not_flipped():
    qs = [q for q in _quotes() if q.market_key == "AH"]
    assert len(qs) == 2
    by_out = {q.outcome: q for q in qs}
    assert by_out["HOME"].line == 0.5
    assert by_out["AWAY"].line == -0.5
    assert by_out["HOME"].bookmaker == "DraftKings"
    assert by_out["AWAY"].bookmaker == "DraftKings"


def test_espn_ah_odds_attached_to_right_side():
    by_out = {q.outcome: q for q in _quotes() if q.market_key == "AH"}
    # -110 americain -> 1.909...
    assert abs(by_out["HOME"].decimal_odds - (1 + 100.0 / 110.0)) < 1e-9
    assert abs(by_out["AWAY"].decimal_odds - (1 + 100.0 / 110.0)) < 1e-9


def test_espn_1x2_and_total_unchanged():
    qs = _quotes()
    x12 = {q.outcome: q.decimal_odds for q in qs if q.market_key == "1X2"}
    assert abs(x12["HOME"] - 2.65) < 1e-9
    assert abs(x12["DRAW"] - 3.20) < 1e-9
    assert abs(x12["AWAY"] - 2.55) < 1e-9
    tot = {(q.outcome, q.line) for q in qs if q.market_key == "TOTAL"}
    assert tot == {("OVER", 2.5), ("UNDER", 2.5)}
