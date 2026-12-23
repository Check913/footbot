# -*- coding: utf-8 -*-
"""Tests multi-sources : corroboration, calibration Beta-Binomial, absences,
reglement des marches (_hit_of), fusion NON destructive xG, historique de cotes
borne, unions du routeur (cotes/absences/resultats) et parsing TheSportsDB.
Aucun reseau : tout est teste hors-ligne."""
import logging
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.crossref import corroboration_bonus, kickoff_agreement, union_absences
from footbot.db import DB
from footbot.engine.absences import HI, LO, absence_factors, count_absences
from footbot.engine.calibration import Calibrator
from footbot.evidence import WEIGHTS
from footbot.models import Match, MatchStats, Quote
from footbot.normalize import norm_team
from footbot.pipeline import _hit_of
from footbot.sources.base import SourceRouter
from footbot.sources.thesportsdb import parse_events


# ---------------- poids de preuves ----------------
def test_weights_sum_with_external_elo():
    assert abs(sum(WEIGHTS.values()) - 1.0) < 1e-9
    assert "external_elo" in WEIGHTS and WEIGHTS["external_elo"] > 0
    # l'ajout d'une composante ne doit pas avoir enleve les autres
    for k in ("history", "odds", "elo", "xg", "referee"):
        assert k in WEIGHTS


# ---------------- corroboration ----------------
def test_corroboration_bonus_bounds():
    assert corroboration_bonus(0) == 0.0
    assert corroboration_bonus(1) == 0.0
    assert abs(corroboration_bonus(2) - 0.04) < 1e-9
    assert abs(corroboration_bonus(3) - 0.08) < 1e-9
    assert corroboration_bonus(10) == 0.08  # plafond : pas de fausse certitude


def test_union_absences_dedup_and_union():
    a = {"arsenal": [{"player": "Saka", "status": "Out"},
                     {"player": "Timber", "status": "Doubtful"}]}
    b = {"arsenal": [{"player": "saka", "status": "Out"},   # doublon (casse)
                     {"player": "Martinelli", "status": "Out"}],
         "everton": [{"player": "Calvert-Lewin", "status": "Injured"}]}
    u = union_absences(a, b)
    names = sorted(e["player"].lower() for e in u["arsenal"])
    assert names == ["martinelli", "saka", "timber"]     # union + dedup
    assert len(u["everton"]) == 1                        # joueur d'une seule source retenu
    assert union_absences(None, {}, {"arsenal": []}) == {}  # entrees virees


def test_kickoff_agreement_tolerance():
    t0 = datetime(2026, 11, 27, 20, 0, tzinfo=timezone.utc)
    assert kickoff_agreement([t0, t0 + timedelta(minutes=10), t0]) == 3
    assert kickoff_agreement([t0, t0 + timedelta(minutes=40)]) == 1
    assert kickoff_agreement([None, None]) == 0


# ---------------- calibration ----------------
def test_calibrator_no_db_is_noop():
    c = Calibrator(None)
    assert c.adjust(0.55) == 0.55
    c.record(0.55, 1.0)  # ne leve pas


def test_calibrator_min_n_gate_and_shrink(tmp_path):
    db = DB(str(tmp_path / "calib.sqlite3"))
    c = Calibrator(db, alpha=10.0, min_n=4)
    b = Calibrator.bin_of(0.6)
    for _ in range(3):                      # sous le seuil : p inchangee
        c.record(0.6, 0.0)
    assert c.adjust(0.6) == 0.6
    c.record(0.6, 0.0)                      # n=4
    # hits=0 -> q = (0 + 10*0.6)/(4+10) = 0.4286 : reajustement vers la realite
    assert abs(c.adjust(0.6) - 6.0 / 14.0) < 1e-9
    # un bucket reellement bon remonte aussi : n=12, hits=8 -> (8+6)/22 = 0.636
    for _ in range(8):
        c.record(0.6, 1.0)
    assert c.adjust(0.6) > 0.6


def test_calibrator_bin_bounds():
    assert Calibrator.bin_of(0.0) == 0
    assert Calibrator.bin_of(1.5) == 9
    assert Calibrator.bin_of(0.55) == 5


# ---------------- absences ----------------
def test_absence_factors_configurable_and_clamped():
    fh, fa = absence_factors(2, 0, w_missing=0.05, w_relief=0.0)
    assert abs(fh - 0.90) < 1e-9 and abs(fa - 1.0) < 1e-9
    # soulagement de l'adversaire plafonne a HI (1.10)
    fh, fa = absence_factors(0, 1, w_missing=0.05, w_relief=0.10)
    assert abs(fh - HI) < 1e-9 and abs(fa - 0.95) < 1e-9
    fh, fa = absence_factors(0, 0)
    assert fh == 1.0 and fa == 1.0
    # clamp meme avec des listes absurdes
    fh, fa = absence_factors(100, 0)
    assert LO <= fh <= HI and LO <= fa <= HI
    # entrees pourries : neutres
    assert absence_factors(None, "x") == (1.0, 1.0)


def test_count_absences_weights_status():
    inj = {"arsenal": [
        {"player": "A", "status": "Out"},
        {"player": "B", "status": "Questionable"},
        {"player": "C", "status": "Suspended"},
    ]}
    # 1 (out) + 0.5 (questionable) + 1 (suspended) = 2.5 : les demi-absences
    # sont conservées (l'ancien int(round(2.5)) = 2 les effaçait)
    assert count_absences(inj, "arsenal") == 2.5
    assert count_absences(inj, "everton") == 0
    assert count_absences(None, "arsenal") == 0


# ---------------- reglement des marches ----------------
def test_hit_of_1x2_and_btts():
    assert _hit_of("1X2", None, "HOME", 2, 1) == 1.0
    assert _hit_of("1X2", None, "AWAY", 2, 1) == 0.0
    assert _hit_of("1X2", None, "DRAW", 1, 1) == 1.0
    assert _hit_of("1X2", None, "DRAW", 2, 0) == 0.0
    assert _hit_of("BTTS", None, "YES", 1, 1) == 1.0
    assert _hit_of("BTTS", None, "YES", 2, 0) == 0.0
    assert _hit_of("BTTS", None, "NO", 0, 0) == 1.0


def test_hit_of_totals_with_push():
    assert _hit_of("TOTAL", 2.5, "OVER", 3, 0) == 1.0
    assert _hit_of("TOTAL", 2.5, "UNDER", 3, 0) == 0.0
    assert _hit_of("TOTAL", 3.0, "OVER", 2, 1) == 0.5   # push
    assert _hit_of("TOTAL", 3.0, "UNDER", 2, 1) == 0.5
    assert _hit_of("TEAM_TOTAL_AWAY", 1.5, "OVER", 2, 2) == 1.0
    assert _hit_of("TEAM_TOTAL_HOME", 2.0, "OVER", 2, 0) == 0.5


def test_hit_of_ah_quarter_and_integer_lines():
    # AH -0.25 domicile, victoire 1-0 : deux demi-mises gagnees -> 1.0
    assert _hit_of("AH", -0.25, "HOME", 1, 0) == 1.0
    # nul 1-1 sur AH -0.25 : demi-mise perdue (sur -0.5) + demi-mise push (sur 0)
    assert _hit_of("AH", -0.25, "HOME", 1, 1) == 0.25
    # defaite 0-1 : 0.0
    assert _hit_of("AH", -0.25, "HOME", 0, 1) == 0.0
    # AH -1.0 domicile, victoire 2-0 : adj = 1 -> win
    assert _hit_of("AH", -1.0, "HOME", 2, 0) == 1.0
    # victoire 1-0 sur -1.0 : push
    assert _hit_of("AH", -1.0, "HOME", 1, 0) == 0.5
    # cote AWAY : ligne invertee
    assert _hit_of("AH", 0.5, "AWAY", 1, 2) == 1.0
    # marches non resolubles avec les buts seuls
    assert _hit_of("CORNERS", 9.5, "OVER", 2, 1) is None
    assert _hit_of("CARDS", 4.5, "OVER", 2, 1) is None


# ---------------- fusion NON destructive (xG) ----------------
def test_merge_team_stats_preserves_and_adds(tmp_path):
    db = DB(str(tmp_path / "merge.sqlite3"))
    espn = MatchStats(date="2026-08-15", league="eng.1", opponent_norm="everton",
                      is_home=True, goals_for=2.0, goals_against=1.0,
                      corners_for=6.0, yellows=1.0)
    db.save_team_stats("arsenal", [espn])
    understat = MatchStats(date="2026-08-15", league="epl", opponent_norm="everton",
                           is_home=True, xg_for=2.1, xg_against=0.9)
    n = db.merge_team_stats("arsenal", [understat])
    assert n == 1
    rows = db.team_history("arsenal", 5)
    assert len(rows) == 1                    # PAS de doublon : meme cle de match
    s = rows[0]
    assert s.corners_for == 6.0              # ESPN preserve
    assert s.xg_for == 2.1                   # Understat ajoute
    assert s.goals_for == 2.0                # valeur existante jamais ecrasee
    # idempotent : re-fusionner la meme valeur ne change rien
    assert db.merge_team_stats("arsenal", [understat]) == 0
    assert len(db.team_history("arsenal", 5)) == 1


# ---------------- historique de cotes borne ----------------
def test_odds_history_bounded_append(tmp_path):
    db = DB(str(tmp_path / "odds.sqlite3"))
    q = Quote("m1", "1X2", None, "HOME", 1.95, "B1", "espn")
    assert db.append_odds_history([q]) == 1
    assert db.append_odds_history([q]) == 0   # identique < 24h : PAS de 2e point
    q2 = Quote("m1", "1X2", None, "HOME", 2.10, "B1", "espn")
    assert db.append_odds_history([q2]) == 1  # la cote a bouge : nouveau point
    rows = db.odds_history_for("m1")
    # les 2 points sont la (l'ordre peut etre ambigu si meme horodatage seconde)
    assert sorted(r["decimal_odds"] for r in rows) == [1.95, 2.10]


# ---------------- unions du routeur ----------------
class _Fake:
    priority = 10

    def __init__(self, name, data=None):
        self.name = name
        self._data = data or {}

    def healthy(self):
        return True

    def _guard(self, fn, match):
        return fn(match)

    def fetch_odds(self, match):
        return self._data.get("odds")

    def fetch_injuries(self, match):
        return self._data.get("inj")

    def fetch_result(self, match):
        return self._data.get("res")


def _match():
    return Match(match_id="m1", source="espn",
                 kickoff_utc=datetime(2026, 11, 27, 20, 0, tzinfo=timezone.utc),
                 home="Arsenal", away="Everton", home_norm="arsenal",
                 away_norm="everton", league="eng.1", league_label="Premier League",
                 referee=None, status="scheduled", alt_ids={})


def test_router_odds_all_unions_sources():
    a = _Fake("espn", {"odds": [Quote("m1", "1X2", None, "HOME", 1.9, "B1", "espn")]})
    b = _Fake("sofascore", {"odds": [Quote("m1", "TOTAL", 2.5, "OVER", 1.85, "B2", "sofascore")]})
    r = SourceRouter([a, b], logging.getLogger("t"))
    got = r.odds_all(_match())
    assert len(got) == 2
    assert {q.market_key for q in got} == {"1X2", "TOTAL"}


def test_router_injuries_all_union_and_sources():
    a = _Fake("espn", {"inj": {"arsenal": [{"player": "Saka", "status": "Out"}]}})
    b = _Fake("sofascore", {"inj": {"arsenal": [{"player": "Saka", "status": "Out"},
                                                {"player": "Merino", "status": "Out"}]}})
    r = SourceRouter([a, b], logging.getLogger("t"))
    data, names = r.injuries_all(_match())
    assert names == ["espn", "sofascore"]
    assert sorted(e["player"] for e in data["arsenal"]) == ["Merino", "Saka"]


def test_router_result_all_collects_opinions():
    a = _Fake("espn", {"res": {"home_goals": 2, "away_goals": 1}})
    b = _Fake("thesportsdb", {"res": {"home_goals": 2, "away_goals": 1}})
    r = SourceRouter([a, b], logging.getLogger("t"))
    checks = r.result_all(_match())
    assert [c[0] for c in checks] == ["espn", "thesportsdb"]
    assert all(c[1]["home_goals"] == 2 for c in checks)


# ---------------- normalisation multi-plateformes ----------------
def test_norm_team_cross_platform_aliases():
    assert norm_team("West Ham United") == "west ham utd"
    assert norm_team("Hamburg") == "hamburger sv"
    assert norm_team("Guadalajara") == "chivas"
    assert norm_team("VfB Stuttgart") == "stuttgart"
    assert norm_team("Sheffield United") == "sheffield utd"


def test_thesportsdb_parse_events_offline():
    j = {"events": [
        {"idEvent": "e1", "strSport": "Soccer", "strHomeTeam": "Arsenal",
         "strAwayTeam": "Everton", "dateEvent": "2026-11-27", "strTime": "20:00:00",
         "strLeague": "English Premier League", "intHomeScore": "2",
         "intAwayScore": "1", "strTimestamp": "2026-11-27T20:00:00Z",
         "strStatus": "Match Finished"},
        {"idEvent": "e2", "strSport": "Basketball"},   # ignore
        {"idEvent": "e3", "strSport": "Soccer", "strHomeTeam": "", "strAwayTeam": "X",
         "dateEvent": "2026-11-27"},                    # incomplet -> ignore
    ]}
    evs = parse_events(j)
    assert len(evs) == 1
    e = evs[0]
    assert e["home_norm"] == "arsenal" and e["away_norm"] == "everton"
    assert e["hg"] == 2.0 and e["ag"] == 1.0
    assert e["ko"].tzinfo is not None and e["ko"].hour == 20
