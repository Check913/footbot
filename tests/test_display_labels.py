# -*- coding: utf-8 -*-
"""Libelles de ligue lisibles (ESPN -> fr) utilises dans les messages Telegram."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.config import DEFAULTS
from footbot.normalize import league_label


def test_all_default_espn_slugs_have_readable_labels():
    slugs = DEFAULTS["sources"]["espn"]["slugs"]
    assert slugs, "liste de slugs ESPN vide"
    bad = [s for s in slugs if league_label(s) == s]
    assert bad == [], "slugs sans libelle lisible : %s" % bad


def test_known_league_labels():
    assert league_label("eng.1") == "Premier League (ANG)"
    assert league_label("eng.2") == "Championship (ANG)"
    assert league_label("sco.1") == "Premiership (ECO)"
    assert league_label("bel.1") == "Pro League (BEL)"
