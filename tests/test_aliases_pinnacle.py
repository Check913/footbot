# -*- coding: utf-8 -*-
"""Tests des alias noms abreges football-data <-> noms complets Pinnacle/ESPN.

Mesure du 24/12/2026 (saison 2627, E0/E1/D1/SP1/B1/N1/P1/T1) : 25+ noms fdata
abreges ne s'appariaient pas aux noms Pinnacle (score < 0.86), ex. 'Hull' vs
'Hull City', 'Sp Lisbon' vs 'Sporting CP', 'Ein Frankfurt' vs 'Eintracht
Frankfurt'. Ces alias font converger les deux cotes vers la meme cle."""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.normalize import norm_team
from footbot.sources.pinnacle import PinnacleSource

# (nom football-data abrégé, nom Pinnacle complet)
PAIRS = [
    ("Hull", "Hull City"),
    ("Ipswich", "Ipswich Town"),
    ("Nott'm Forest", "Nottingham Forest"),
    ("Birmingham", "Birmingham City"),
    ("Bolton", "Bolton Wanderers"),
    ("Charlton", "Charlton Athletic"),
    ("Lincoln", "Lincoln City"),
    ("Preston", "Preston North End"),
    ("Stoke", "Stoke City"),
    ("Ein Frankfurt", "Eintracht Frankfurt"),
    ("Ath Madrid", "Atletico Madrid"),
    ("Celta", "Celta Vigo"),
    ("La Coruna", "Deportivo La Coruna"),
    ("Santander", "Racing Santander"),
    ("Sociedad", "Real Sociedad"),
    ("Vallecano", "Rayo Vallecano"),
    ("Antwerp", "Royal Antwerp"),
    ("Kortrijk", "KV Kortrijk"),
    ("St Truiden", "Sint Truidense"),
    ("Waregem", "Zulte Waregem"),
    ("Westerlo", "KVC Westerlo"),
    ("Cambuur", "Cambuur Leeuwarden"),
    ("Den Haag", "ADO Den Haag"),
    ("For Sittard", "Fortuna Sittard"),
    ("Zwolle", "PEC Zwolle"),
    ("Sp Lisbon", "Sporting CP"),
    ("Sp Braga", "Braga"),
    ("Estrela", "Estrela da Amadora"),
    ("Nacional", "Nacional da Madeira"),
    ("Rizespor", "Caykur Rizespor"),
    ("Corum", "Corum Belediyespor"),
    ("Buyuksehyr", "Istanbul Basaksehir"),
    # bel.1 : noms ESPN vs Pinnacle (verifies le 24/12/2026 sur le snapshot Pinnacle)
    ("Royal Charleroi SC", "Charleroi"),
    ("OH Leuven", "Oud-Heverlee Leuven"),
    ("Waasland-Beveren", "Beveren"),
]


def test_fdata_short_names_match_pinnacle_names():
    bad = []
    for fd, pin in PAIRS:
        if norm_team(fd) != norm_team(pin):
            bad.append((fd, norm_team(fd), pin, norm_team(pin)))
    assert bad == [], bad


def test_aliases_do_not_break_known_canonical_names():
    # non-regression : les noms canoniques deja utilises restent stables
    assert norm_team("Manchester United") == "manchester utd"
    assert norm_team("Tottenham") == "tottenham"
    assert norm_team("Wolverhampton") == "wolverhampton"
    assert norm_team("Nottingham Forest") == "nottingham forest"
    assert norm_team("Brighton & Hove Albion") == "brighton"
    assert norm_team("Paris SG") == "paris saint germain"
    assert norm_team("Arsenal") == "arsenal"
    assert norm_team("Liverpool") == "liverpool"
    # un nom inconnu reste inchange
    assert norm_team("Some Random FC") == "some random"


def test_find_matchup_with_fdata_abbreviated_home():
    """Le Match fdata ('Hull') doit apparier le matchup Pinnacle 'Hull City'."""
    cfg = type("C", (), {"get": lambda self, p, d=None: d})()
    s = PinnacleSource(cfg, None, type("D", (), {"record_health": lambda *a, **k: None})(),
                       type("L", (), {"__getattr__": lambda self, k: lambda *a, **kw: None})())
    ko = datetime(2026, 12, 26, 17, 30, tzinfo=timezone.utc)
    from footbot.models import Match
    matchups = [{"id": 100, "type": "matchup", "units": "Regular", "parentId": None,
                 "startTime": "2026-12-26T17:30:00Z",
                 "participants": [{"alignment": "home", "name": "Hull City"},
                                  {"alignment": "away", "name": "Liverpool"}]}]
    m = Match(match_id="fd:E0#2026-12-26#hull#liverpool", source="fdata",
              kickoff_utc=ko, home="Hull", away="Liverpool",
              home_norm=norm_team("Hull"), away_norm=norm_team("Liverpool"),
              league="E0")
    assert m.home_norm == "hull city"
    assert s._find_matchup(matchups, m)["id"] == 100
