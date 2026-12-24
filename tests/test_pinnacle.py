# -*- coding: utf-8 -*-
"""Tests hors-ligne de la source Pinnacle (API guest) :
mapping des marches reels (1X2, TOTAL toutes lignes, AH, totaux equipe,
CORNERS, BTTS), conversion des cotes americaines, appariement du match
(equipes normalisees + horaire), et filtrage (periodes, marches fermes)."""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.config import Config
from footbot.models import Match
from footbot.sources.pinnacle import PinnacleSource, american_to_decimal


class _Log:
    def info(self, *a, **k): pass
    def warning(self, *a, **k): pass
    def error(self, *a, **k): pass
    def debug(self, *a, **k): pass
    def exception(self, *a, **k): pass


class _DB:
    def record_health(self, *a, **k): pass


MAIN_ID = 100
RELATED = [
    {"id": 100, "type": "matchup", "units": "Regular", "parentId": None,
     "participants": [{"alignment": "home", "name": "Hull City"},
                      {"alignment": "away", "name": "Liverpool"}]},
    {"id": 101, "type": "matchup", "units": "Corners", "parentId": 100,
     "participants": [{"alignment": "home", "name": "Hull City (Corners)"},
                      {"alignment": "away", "name": "Liverpool (Corners)"}]},
    {"id": 102, "type": "special", "units": "Regular", "parentId": 100,
     "special": {"category": "Team Props", "description": "Both Teams To Score?"},
     "participants": [{"id": 7, "name": "Yes"}, {"id": 8, "name": "No"}]},
    {"id": 103, "type": "special", "units": "Regular", "parentId": 100,
     "special": {"category": "Team Props", "description": "Both Teams To Score? 1st Half"},
     "participants": [{"id": 9, "name": "Yes"}, {"id": 10, "name": "No"}]},
]
MARKETS = [
    {"matchupId": 100, "type": "moneyline", "period": 0, "status": "open",
     "prices": [{"designation": "home", "price": 490},
                {"designation": "away", "price": -181},
                {"designation": "draw", "price": 353}]},
    {"matchupId": 100, "type": "total", "period": 0, "status": "open",
     "prices": [{"designation": "over", "points": 2.25, "price": -100},
                {"designation": "under", "points": 2.25, "price": -112}]},
    {"matchupId": 100, "type": "spread", "period": 0, "status": "open",
     "prices": [{"designation": "home", "points": 1.0, "price": -102},
                {"designation": "away", "points": -1.0, "price": -108}]},
    {"matchupId": 100, "type": "team_total", "period": 0, "status": "open", "side": "home",
     "prices": [{"designation": "over", "points": 1.5, "price": 252},
                {"designation": "under", "points": 1.5, "price": -331}]},
    {"matchupId": 100, "type": "total", "period": 1, "status": "open",
     "prices": [{"designation": "over", "points": 0.75, "price": -268},
                {"designation": "under", "points": 0.75, "price": 211}]},
    {"matchupId": 101, "type": "total", "period": 0, "status": "open",
     "prices": [{"designation": "over", "points": 9.5, "price": -127},
                {"designation": "under", "points": 9.5, "price": 103}]},
    {"matchupId": 102, "type": "moneyline", "period": 0, "status": "open",
     "prices": [{"participantId": 7, "price": -143},
                {"participantId": 8, "price": 122}]},
    {"matchupId": 102, "type": "moneyline", "period": 0, "status": "closed",
     "prices": [{"participantId": 7, "price": 500},
                {"participantId": 8, "price": -800}]},
    {"matchupId": 103, "type": "moneyline", "period": 0, "status": "open",
     "prices": [{"participantId": 9, "price": -120},
                {"participantId": 10, "price": 100}]},
]


def _src():
    cfg = Config("absent.json")
    s = PinnacleSource(cfg, None, _DB(), _Log())
    s._league_map = {"E0": 1980}
    s._league_map_exp = 1e18
    return s


def _by_key(quotes):
    return {(q.market_key, q.line, q.outcome): q for q in quotes}


def test_american_to_decimal():
    assert abs(american_to_decimal(490) - 5.9) < 1e-9
    assert abs(american_to_decimal(-181) - (1 + 100 / 181.0)) < 1e-9
    assert american_to_decimal(0) is None
    assert american_to_decimal("abc") is None


def test_payload_maps_real_markets_only():
    qs = _srv_quotes()
    byk = _by_key(qs)
    assert abs(byk[("1X2", None, "HOME")].decimal_odds - 5.9) < 1e-9
    assert abs(byk[("1X2", None, "DRAW")].decimal_odds - 4.53) < 1e-9
    assert ("TOTAL", 2.25, "OVER") in byk and ("TOTAL", 2.25, "UNDER") in byk
    assert byk[("AH", 1.0, "HOME")].decimal_odds > 1.9
    assert byk[("AH", -1.0, "AWAY")].decimal_odds > 1.9
    assert ("TEAM_TOTAL_HOME", 1.5, "OVER") in byk
    assert ("CORNERS", 9.5, "OVER") in byk
    assert abs(byk[("BTTS", None, "YES")].decimal_odds - (1 + 100 / 143.0)) < 1e-9
    assert abs(byk[("BTTS", None, "NO")].decimal_odds - 2.22) < 1e-9
    # aucune quote hors des marches modelises / periodes autorisees
    assert all(q.market_key in ("1X2", "TOTAL", "AH", "TEAM_TOTAL_HOME",
                                "CORNERS", "BTTS") for q in qs)
    assert not any(q.line == 0.75 for q in qs)      # 1re mi-temps ignoree
    assert all(q.bookmaker == "Pinnacle" and q.source == "pinnacle" for q in qs)
    # le marche BTTS ferme ne produit pas de doublon
    assert len([q for q in qs if q.market_key == "BTTS"]) == 2
    assert len([q for q in qs if q.market_key == "1X2"]) == 3


def _srv_quotes():
    s = _src()
    return s.quotes_from_payload("m:1", MAIN_ID, RELATED, MARKETS)


def test_find_matchup_normalized_and_kickoff():
    s = _src()
    matchups = [
        {"id": 200, "type": "matchup", "units": "Regular", "parentId": None,
         "startTime": "2026-12-26T15:00:00Z",
         "participants": [{"alignment": "home", "name": "Everton"},
                          {"alignment": "away", "name": "Sunderland"}]},
        {"id": 100, "type": "matchup", "units": "Regular", "parentId": None,
         "startTime": "2026-12-26T17:30:00Z",
         "participants": [{"alignment": "home", "name": "Hull City"},
                          {"alignment": "away", "name": "Liverpool"}]},
        {"id": 101, "type": "matchup", "units": "Corners", "parentId": 100,
         "startTime": "2026-12-26T17:30:00Z",
         "participants": [{"alignment": "home", "name": "Hull City (Corners)"},
                          {"alignment": "away", "name": "Liverpool (Corners)"}]},
    ]
    ko = datetime(2026, 12, 26, 17, 30, tzinfo=timezone.utc)
    m = Match(match_id="fdata:E0#2026-12-26#hull city#liverpool", source="fdata",
              kickoff_utc=ko, home="Hull City", away="Liverpool",
              home_norm="hull city", away_norm="liverpool", league="E0")
    assert s._find_matchup(matchups, m)["id"] == 100
    m2 = Match(match_id="x", source="fdata", kickoff_utc=ko, home="Arsenal",
               away="Liverpool", home_norm="arsenal", away_norm="liverpool", league="E0")
    assert s._find_matchup(matchups, m2) is None
    m3 = Match(match_id="y", source="fdata",
               kickoff_utc=datetime(2026, 12, 27, 17, 30, tzinfo=timezone.utc),
               home="Hull City", away="Liverpool", home_norm="hull city",
               away_norm="liverpool", league="E0")
    assert s._find_matchup(matchups, m3) is None


def test_fetch_odds_end_to_end_with_fake_json():
    s = _src()
    matchups = [{"id": MAIN_ID, "type": "matchup", "units": "Regular", "parentId": None,
                 "startTime": "2026-12-26T17:30:00Z",
                 "participants": [{"alignment": "home", "name": "Hull City"},
                                  {"alignment": "away", "name": "Liverpool"}]}]
    payloads = {
        "https://guest.api.arcadia.pinnacle.com/0.1/leagues/1980/matchups?withSpecials=false": matchups,
        "https://guest.api.arcadia.pinnacle.com/0.1/matchups/100/related": RELATED,
        "https://guest.api.arcadia.pinnacle.com/0.1/matchups/100/markets/related/straight": MARKETS,
    }
    s._json = lambda url, kind, memo_s=0: payloads.get(url)
    ko = datetime(2026, 12, 26, 17, 30, tzinfo=timezone.utc)
    m = Match(match_id="fdata:E0#2026-12-26#hull city#liverpool", source="fdata",
              kickoff_utc=ko, home="Hull City", away="Liverpool",
              home_norm="hull city", away_norm="liverpool", league="E0")
    qs = s.fetch_odds(m)
    assert len(qs) == 13  # 3 (1X2) + 2 (TOTAL) + 2 (AH) + 2 (TT) + 2 (CORNERS) + 2 (BTTS)
    assert all(q.match_id == m.match_id for q in qs)
    # ligue non mappee -> rien (aucune requete)
    m_other = Match(match_id="z", source="fdata", kickoff_utc=ko, home="X", away="Y",
                    home_norm="x", away_norm="y", league="G1")
    assert s.fetch_odds(m_other) == []


def test_pinnacle_enabled_in_default_config():
    cfg = Config("absent.json")
    assert cfg.get("sources.pinnacle.enabled") is True
    assert cfg.get("http.ttl.pin_markets", 0) > 0
    assert cfg.get("http.ttl.pin_matchups", 0) > 0


def test_pinnacle_lines_evaluated_by_selector():
    """Les lignes Pinnacle (TOTAL/AH/TT 2.5-3.5/CORNERS 9-11/BTTS) entrent
    dans le selecteur sans erreur et sont bien evaluees (aucune cote inventee)."""
    from types import SimpleNamespace
    from footbot.engine.goals import build_score_matrix, market_probs_from_matrix
    from footbot.engine.props import PropsModel
    from footbot.engine.selector import select_best

    s = _src()
    rel = RELATED + [
        {"id": 104, "type": "special", "units": "Regular", "parentId": 100,
         "special": {"category": "Team Props", "description": "Both Teams To Score?"},
         "participants": [{"id": 7, "name": "Yes"}, {"id": 8, "name": "No"}]},
    ]
    mk = MARKETS + [
        {"matchupId": 101, "type": "total", "period": 0, "status": "open",
         "prices": [{"designation": "over", "points": 10.5, "price": 105},
                    {"designation": "under", "points": 10.5, "price": -125}]},
        {"matchupId": 100, "type": "spread", "period": 0, "status": "open",
         "prices": [{"designation": "home", "points": 1.25, "price": 180},
                    {"designation": "away", "points": -1.25, "price": -220}]},
        {"matchupId": 100, "type": "team_total", "period": 0, "status": "open", "side": "home",
         "prices": [{"designation": "over", "points": 2.5, "price": 110},
                    {"designation": "under", "points": 2.5, "price": -130}]},
        {"matchupId": 100, "type": "total", "period": 0, "status": "open",
         "prices": [{"designation": "over", "points": 3.0, "price": -110},
                    {"designation": "under", "points": 3.0, "price": -110}]},
    ]
    qs = s.quotes_from_payload("m:1", MAIN_ID, rel, mk)
    best = {}
    for q in qs:
        cur = best.get((q.market_key, q.line, q.outcome))
        if cur is None or q.decimal_odds > cur["odds"]:
            best[(q.market_key, q.line, q.outcome)] = {
                "odds": q.decimal_odds, "bookmaker": q.bookmaker, "source": q.source}
    matrix = build_score_matrix(1.55, 1.25, rho=-0.05)
    total_lines = sorted({l for (k, l, o) in best if k == "TOTAL" and l is not None})
    ah_lines = sorted({l for (k, l, o) in best if k == "AH" and l is not None} |
                      {-l for (k, l, o) in best if k == "AH" and l is not None})
    probs = market_probs_from_matrix(matrix, total_lines=total_lines, ah_lines=ah_lines)
    prof = SimpleNamespace(corners_for=6.0, corners_against=4.0,
                           shots_for=12.0, shots_against=10.0,
                           sot_for=4.0, sot_against=3.0,
                           yellows=2.0, reds=0.1)
    props = PropsModel(prof, prof, referee=None)
    match = Match(match_id="m:1", source="fdata",
                  kickoff_utc=datetime(2026, 12, 26, 17, 30, tzinfo=timezone.utc),
                  home="Hull City", away="Liverpool", home_norm="hull city",
                  away_norm="liverpool", league="E0")
    cfg = Config("absent.json")
    analysis, rec = select_best(match, matrix, probs, props, best, cfg,
                                completeness=0.9, risks=[], missing=[], evidence=[],
                                n_history_home=14, n_history_away=14)
    keys = {e.market_key for e in analysis.markets}
    assert {"1X2", "TOTAL", "AH", "TEAM_TOTAL_HOME", "CORNERS", "BTTS"} <= keys
    assert any(e.market_key == "TEAM_TOTAL_HOME" and e.line == 2.5 for e in analysis.markets)
    assert any(e.market_key == "AH" and e.line == 1.25 for e in analysis.markets)
    assert any(e.market_key == "CORNERS" and e.line == 10.5 for e in analysis.markets)
    assert any(e.market_key == "TOTAL" and e.line == 3.0 for e in analysis.markets)
    # le handicap exterieur est lu avec la ligne miroir (perspective domicile)
    ev_away = [e for e in analysis.markets if e.market_key == "AH" and e.line == -1.25
               and e.outcome == "AWAY"]
    assert ev_away and ev_away[0].model_prob is not None and 0.0 < ev_away[0].model_prob < 1.0
    # pas de crash et coherence : recommandation eventuelle bien formee
    if rec is not None:
        assert rec.market_key in {"1X2", "TOTAL", "AH", "TEAM_TOTAL_HOME", "CORNERS", "BTTS"}
        assert rec.odds >= 1.15
        # le bookmaker ne doit pas dupliquer la source (Pinnacle, pas 'Pinnacle (pinnacle)')
        assert rec.bookmaker == "Pinnacle", rec.bookmaker
