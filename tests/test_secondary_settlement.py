# -*- coding: utf-8 -*-
"""Tests du reglement des marches secondaires (CORNERS, CARDS_Y, SHOTS,
SHOTS_OT) : resolution dans _hit_of uniquement quand les compteurs sont
fournis (jamais inventes), persistance dans outcomes.stats, migration douce
des anciennes bases, propagation des compteurs football-data, calibration et
apprentissage des agents. Hors-ligne, DB isolee par test."""
import logging
import os
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.agents import build_team
from footbot.agents.valuehunt import ValueHunt
from footbot.db import DB
from footbot.models import Match
from footbot.pipeline import Pipeline, _hit_of, _result_stats
from footbot.sources.fdata import FdataSource


class _Cfg(dict):
    def get(self, path, default=None):
        cur = self
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur


def _match(mid="m:1", hours_delta=-3):
    ko = datetime.now(timezone.utc) + timedelta(hours=hours_delta)
    return Match(match_id=mid, source="fdata", kickoff_utc=ko, home="Arsenal",
                 away="Everton", home_norm="arsenal", away_norm="everton",
                 league="E0", league_label="Premier League", referee=None,
                 status="scheduled", alt_ids={})


def _insert_rec(db, match_id, market="1X2", line=None, outcome="HOME",
                odds=2.10, model_prob=0.60):
    payload = '{"outcome": "%s"}' % outcome
    db.exec(
        """INSERT OR REPLACE INTO recommendations
           (match_id, market_key, line, selection, odds, model_prob, edge, ev,
            confidence, stake_units, payload, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (match_id, market, line, "test", odds, model_prob, 0.10, 0.15, 0.7,
         1.0, payload, datetime.now(timezone.utc).isoformat()))


_STATS = {"corners_home": 6, "corners_away": 4,        # 10 corners
          "yellows_home": 2, "yellows_away": 3,        # 5 jaunes
          "shots_home": 12, "shots_away": 9,           # 21 tirs
          "sot_home": 5, "sot_away": 3}                # 8 tirs cadres


# ---------------- resolution _hit_of ----------------
def test_hit_of_secondary_without_stats_stays_none():
    # sans compteurs, un marche secondaire reste non reglable (jamais invente)
    assert _hit_of("CORNERS", 9.5, "OVER", 2, 1) is None
    assert _hit_of("CARDS_Y", 3.5, "OVER", 2, 1) is None
    assert _hit_of("SHOTS", 19.5, "OVER", 2, 1) is None
    assert _hit_of("SHOTS_OT", 8.5, "UNDER", 2, 1) is None
    assert _hit_of("CORNERS", 9.5, "OVER", 2, 1, stats={}) is None
    # compteurs partiels : les DEUX cotes du marche sont exiges
    assert _hit_of("CORNERS", 9.5, "OVER", 2, 1,
                   stats={"corners_home": 8}) is None
    assert _hit_of("CORNERS", 9.5, "OVER", 2, 1,
                   stats={"corners_home": 8, "corners_away": None}) is None
    # issue inconnue ou ligne absente : non reglable
    assert _hit_of("CORNERS", 9.5, "YES", 2, 1, stats=_STATS) is None
    assert _hit_of("CORNERS", None, "OVER", 2, 1, stats=_STATS) is None
    # un marche non secondaire n'est pas affecte par des stats parasites
    assert _hit_of("CARDS", 4.5, "OVER", 2, 1, stats=_STATS) is None


def test_hit_of_secondary_markets_and_push():
    # corners 10
    assert _hit_of("CORNERS", 9.5, "OVER", 1, 1, stats=_STATS) == 1.0
    assert _hit_of("CORNERS", 9.5, "UNDER", 1, 1, stats=_STATS) == 0.0
    assert _hit_of("CORNERS", 10.0, "OVER", 1, 1, stats=_STATS) == 0.5  # push
    assert _hit_of("CORNERS", 10.0, "UNDER", 1, 1, stats=_STATS) == 0.5
    # cartons jaunes 5
    assert _hit_of("CARDS_Y", 4.5, "OVER", 1, 1, stats=_STATS) == 1.0
    assert _hit_of("CARDS_Y", 5.5, "OVER", 1, 1, stats=_STATS) == 0.0
    assert _hit_of("CARDS_Y", 5.5, "UNDER", 1, 1, stats=_STATS) == 1.0
    # tirs 21
    assert _hit_of("SHOTS", 19.5, "OVER", 1, 1, stats=_STATS) == 1.0
    assert _hit_of("SHOTS", 21.0, "OVER", 1, 1, stats=_STATS) == 0.5
    # tirs cadres 8
    assert _hit_of("SHOTS_OT", 8.5, "UNDER", 1, 1, stats=_STATS) == 1.0
    assert _hit_of("SHOTS_OT", 7.5, "OVER", 1, 1, stats=_STATS) == 1.0
    # un zero est une mesure valide (0 corner = UNDER gagnant)
    z = {"corners_home": 0, "corners_away": 0}
    assert _hit_of("CORNERS", 8.5, "UNDER", 1, 1, stats=z) == 1.0
    assert _hit_of("CORNERS", 8.5, "OVER", 1, 1, stats=z) == 0.0


def test_hit_of_secondary_quarter_lines():
    # 10 corners, ligne 9.75 = demi-mises 9.5 (gagne) et 10.0 (push)
    assert _hit_of("CORNERS", 9.75, "OVER", 1, 1, stats=_STATS) == 0.75
    assert _hit_of("CORNERS", 9.75, "UNDER", 1, 1, stats=_STATS) == 0.25
    # 5 jaunes, ligne 4.75 = 4.5 (OVER gagne) et 5.0 (push)
    assert _hit_of("CARDS_Y", 4.75, "OVER", 1, 1, stats=_STATS) == 0.75


def test_result_stats_extraction_filters_and_parses():
    assert _result_stats({"home_goals": 1, "away_goals": 0}) is None
    assert _result_stats(None) is None
    got = _result_stats({"corners_home": "6", "corners_away": 4.0,
                         "yellows_home": None, "inconnu": 9,
                         "shots_home": "abc"})
    assert got == {"corners_home": 6.0, "corners_away": 4.0}


# ---------------- persistance / migration ----------------
def test_db_outcome_stats_roundtrip(tmp_path):
    db = DB(str(tmp_path / "sec.sqlite3"))
    db.save_outcome("s:1", 1, 1, stats={"corners_home": 6, "corners_away": 4})
    assert db.outcome_stats("s:1") == {"corners_home": 6.0, "corners_away": 4.0}
    # sans stats : colonne NULL, aucune valeur inventee
    db.save_outcome("s:2", 2, 0)
    assert db.outcome_stats("s:2") is None
    # reecriture sans stats : les anciennes stats sont bien effacees
    db.save_outcome("s:1", 1, 1)
    assert db.outcome_stats("s:1") is None


def test_db_migration_adds_stats_to_legacy_outcomes(tmp_path):
    path = str(tmp_path / "legacy.sqlite3")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE outcomes (match_id TEXT PRIMARY KEY, "
                "home_goals REAL, away_goals REAL, recorded_at TEXT)")
    con.execute("INSERT INTO outcomes VALUES ('old:1', 2, 1, "
                "'2026-01-01T00:00:00+00:00')")
    con.commit()
    con.close()
    db = DB(path)
    cols = {r["name"] for r in db.query("PRAGMA table_info(outcomes)")}
    assert "stats" in cols
    # ligne historique intacte, sans stats
    row = db.query("SELECT home_goals, away_goals FROM outcomes "
                   "WHERE match_id='old:1'")[0]
    assert row["home_goals"] == 2.0 and row["away_goals"] == 1.0
    assert db.outcome_stats("old:1") is None
    # la base migree accepte de nouveau les stats
    db.save_outcome("new:1", 0, 0, stats={"shots_home": 7, "shots_away": 5})
    assert db.outcome_stats("new:1") == {"shots_home": 7.0, "shots_away": 5.0}
    # migration idempotente
    DB(path)
    assert db.outcome_stats("new:1") == {"shots_home": 7.0, "shots_away": 5.0}


# ---------------- source football-data ----------------
def test_fdata_fetch_result_includes_secondary_counters(tmp_path):
    d = date(2026, 12, 21)
    csv_text = (
        "Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,HC,AC,HY,AY,HS,AS,HST,AST\n"
        f"E0,{d.strftime('%d/%m/%Y')},Arsenal,Everton,1,1,6,4,2,0,12,9,5,3\n")

    class _F:
        def get(self, url, kind=None, respect_robots=False):
            return SimpleNamespace(status=200, text=csv_text)

    db = DB(str(tmp_path / "fdsec.sqlite3"))
    ad = FdataSource(_Cfg({"sources": {"fdata": {"divisions": ["E0"]}}}),
                     _F(), db, logging.getLogger("t"))
    m = Match(match_id="fd:E0#2026-12-21#arsenal#everton", source="fdata",
              kickoff_utc=datetime(d.year, d.month, d.day, 20, 0, tzinfo=timezone.utc),
              home="Arsenal", away="Everton", home_norm="arsenal",
              away_norm="everton", league="E0", league_label="Premier League",
              referee=None, status="scheduled", alt_ids={})
    res = ad.fetch_result(m)
    assert res["home_goals"] == 1.0 and res["away_goals"] == 1.0
    assert res["corners_home"] == 6.0 and res["corners_away"] == 4.0
    # AY=0 est conserve : c'est une mesure valide, pas une donnee absente
    assert res["yellows_home"] == 2.0 and res["yellows_away"] == 0.0
    assert res["shots_home"] == 12.0 and res["shots_away"] == 9.0
    assert res["sot_home"] == 5.0 and res["sot_away"] == 3.0


def test_fdata_fetch_result_omits_missing_counter_columns(tmp_path):
    d = date(2026, 12, 20)
    csv_text = (
        "Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,HC,AC\n"
        f"E0,{d.strftime('%d/%m/%Y')},Arsenal,Everton,2,0,7,3\n")

    class _F:
        def get(self, url, kind=None, respect_robots=False):
            return SimpleNamespace(status=200, text=csv_text)

    db = DB(str(tmp_path / "fdsec2.sqlite3"))
    ad = FdataSource(_Cfg({"sources": {"fdata": {"divisions": ["E0"]}}}),
                     _F(), db, logging.getLogger("t"))
    m = Match(match_id="fd:E0#2026-12-20#arsenal#everton", source="fdata",
              kickoff_utc=datetime(d.year, d.month, d.day, 20, 0, tzinfo=timezone.utc),
              home="Arsenal", away="Everton", home_norm="arsenal",
              away_norm="everton", league="E0", league_label="Premier League",
              referee=None, status="scheduled", alt_ids={})
    res = ad.fetch_result(m)
    assert res["corners_home"] == 7.0 and res["corners_away"] == 3.0
    # colonnes absentes du CSV : aucune cle inventee
    for k in ("yellows_home", "yellows_away", "shots_home", "shots_away",
              "sot_home", "sot_away"):
        assert k not in res


# ---------------- pipeline : persistance + calibration ----------------
class _Router:
    def __init__(self, results):
        self._results = results

    def result_all(self, m):
        return self._results

    def result(self, m):
        return None, None


def test_results_update_persists_stats_and_calibrates_corners(tmp_path):
    db = DB(str(tmp_path / "sec1.sqlite3"))
    cfg = _Cfg({"timezone": "UTC", "agents": {"enabled": False},
                "calibration": {"alpha": 12.0, "min_n": 4}})
    db.upsert_match(_match("c:1"))
    _insert_rec(db, "c:1", market="CORNERS", line=9.5, outcome="OVER",
                odds=1.90, model_prob=0.55)
    # une reco dont le marche n'a pas de compteurs : reste non resolue
    _insert_rec(db, "c:1", market="SHOTS_OT", line=4.5, outcome="OVER",
                odds=1.95, model_prob=0.50)
    router = _Router([("fdata", {"home_goals": 1, "away_goals": 1,
                                 "corners_home": 6, "corners_away": 5})])
    pipe = Pipeline(cfg, db, logging.getLogger("t"), router)
    stats = pipe.results_update(datetime.now(timezone.utc))
    assert stats["recorded"] == 1
    # seule CORNERS (10 > 9.5) est reglee ; SHOTS_OT sans stats est ignoree
    assert stats["calibrated"] == 1
    assert db.outcome_stats("c:1") == {"corners_home": 6.0, "corners_away": 5.0}
    # la calibration a bien enregistre un succes dans le bucket du marche
    row = db.query("SELECT n, hits FROM calib WHERE bucket=?",
                   (int(0.55 * 10),))[0]
    assert row["n"] == 1 and row["hits"] == 1.0
    mrow = db.query("SELECT n, hits FROM calib_market WHERE market_key='CORNERS' "
                    "AND bucket=?", (int(0.55 * 10),))[0]
    assert mrow["n"] == 1 and mrow["hits"] == 1.0


def test_results_update_without_stats_leaves_secondary_unsettled(tmp_path):
    db = DB(str(tmp_path / "sec2.sqlite3"))
    cfg = _Cfg({"timezone": "UTC", "agents": {"enabled": False},
                "calibration": {"alpha": 12.0, "min_n": 4}})
    db.upsert_match(_match("c:2"))
    _insert_rec(db, "c:2", market="CORNERS", line=9.5, outcome="OVER",
                odds=1.90, model_prob=0.55)
    router = _Router([("espn", {"home_goals": 2, "away_goals": 1})])
    pipe = Pipeline(cfg, db, logging.getLogger("t"), router)
    stats = pipe.results_update(datetime.now(timezone.utc))
    assert stats["recorded"] == 1
    assert stats["calibrated"] == 0
    assert db.outcome_stats("c:2") is None
    assert not db.query("SELECT 1 FROM calib_market WHERE market_key='CORNERS'")


def test_results_update_takes_stats_from_concordant_second_source(tmp_path):
    db = DB(str(tmp_path / "sec3.sqlite3"))
    cfg = _Cfg({"timezone": "UTC", "agents": {"enabled": False},
                "calibration": {"alpha": 12.0, "min_n": 4}})
    db.upsert_match(_match("c:3"))
    _insert_rec(db, "c:3", market="SHOTS", line=19.5, outcome="OVER",
                odds=1.90, model_prob=0.58)
    router = _Router([
        ("espn", {"home_goals": 1, "away_goals": 1}),          # buts seuls
        ("fdata", {"home_goals": 1, "away_goals": 1,           # concordant + stats
                   "shots_home": 12, "shots_away": 9}),
    ])
    pipe = Pipeline(cfg, db, logging.getLogger("t"), router)
    stats = pipe.results_update(datetime.now(timezone.utc))
    assert stats["recorded"] == 1 and stats["conflicts"] == 0
    assert stats["calibrated"] == 1
    assert db.outcome_stats("c:3") == {"shots_home": 12.0, "shots_away": 9.0}


def test_results_update_ignores_stats_from_conflicting_source(tmp_path):
    db = DB(str(tmp_path / "sec4.sqlite3"))
    cfg = _Cfg({"timezone": "UTC", "agents": {"enabled": False},
                "calibration": {"alpha": 12.0, "min_n": 4}})
    db.upsert_match(_match("c:4"))
    _insert_rec(db, "c:4", market="CORNERS", line=9.5, outcome="OVER",
                odds=1.90, model_prob=0.55)
    router = _Router([
        ("espn", {"home_goals": 1, "away_goals": 1}),
        # desaccord de score : ses compteurs ne doivent pas etre utilises
        ("fdata", {"home_goals": 2, "away_goals": 1,
                   "corners_home": 9, "corners_away": 5}),
    ])
    pipe = Pipeline(cfg, db, logging.getLogger("t"), router)
    stats = pipe.results_update(datetime.now(timezone.utc))
    assert stats["recorded"] == 1 and stats["conflicts"] == 1
    assert stats["calibrated"] == 0
    assert db.outcome_stats("c:4") is None


def test_results_update_manual_override_keeps_existing_stats(tmp_path):
    # pending_outcomes exclut normalement les matchs deja dans outcomes ; la
    # sous-classe force la branche override sur un match qui a deja des stats
    # (defense : une correction de score ne doit pas les effacer).
    class _DBKeep(DB):
        def pending_outcomes(self, before_iso):
            return [dict(r) for r in self.query(
                "SELECT * FROM matches WHERE match_id='c:5'")]

    db = _DBKeep(str(tmp_path / "sec5.sqlite3"))
    cfg = _Cfg({"timezone": "UTC", "agents": {"enabled": False},
                "calibration": {"alpha": 12.0, "min_n": 4}})
    db.upsert_match(_match("c:5"))
    db.save_outcome("c:5", 1, 1, stats={"corners_home": 6, "corners_away": 5})
    db.set_result_override("c:5", 2, 1, note="tg:1")
    _insert_rec(db, "c:5", market="CORNERS", line=9.5, outcome="OVER",
                odds=1.90, model_prob=0.55)
    pipe = Pipeline(cfg, db, logging.getLogger("t"), _Router([]))
    stats = pipe.results_update(datetime.now(timezone.utc))
    assert stats["recorded"] == 1
    row = db.query("SELECT home_goals, away_goals FROM outcomes "
                   "WHERE match_id='c:5'")[0]
    assert row["home_goals"] == 2.0 and row["away_goals"] == 1.0
    # le score est corrige, les compteurs secondaires ne sont pas effaces
    assert db.outcome_stats("c:5") == {"corners_home": 6.0, "corners_away": 5.0}
    assert stats["calibrated"] == 1


# ---------------- agents : apprentissage + digest ----------------
def test_team_learn_from_result_settles_secondary_with_stats(tmp_path):
    db = DB(str(tmp_path / "sec6.sqlite3"))
    cfg = _Cfg({"agents": {"enabled": True}, "timezone": "UTC"})
    log = logging.getLogger("t")
    db.save_verdict("t:1", "CORNERS", "CONFIRM", 70.0, [],
                    {"market_key": "CORNERS", "line": 9.5, "outcome": "OVER"})
    team = build_team(cfg, db, log, None)
    assert team is not None
    # sans stats : verdict non reglable -> marque scored mais pas compte
    assert team.learn_from_result("t:1", 1, 1) == 0
    assert db.query("SELECT scored FROM value_verdicts WHERE match_id='t:1'"
                    )[0]["scored"] == 1

    # avec stats : le verdict est regle (10 corners > 9.5 -> hit)
    db.save_verdict("t:2", "CORNERS", "CONFIRM", 70.0, [],
                    {"market_key": "CORNERS", "line": 9.5, "outcome": "OVER"})
    n = team.learn_from_result("t:2", 1, 1,
                               stats={"corners_home": 6, "corners_away": 5})
    assert n == 1
    assert db.query("SELECT scored FROM value_verdicts WHERE match_id='t:2'"
                    )[0]["scored"] == 1


def test_valuehunt_digest_perf_counts_secondary_with_stats(tmp_path):
    db = DB(str(tmp_path / "sec7.sqlite3"))
    cfg = _Cfg({"timezone": "UTC", "value": {"digest_top": 1}})
    db.save_verdict("v:1", "CORNERS", "CONFIRM", 72.0, [],
                    {"market_key": "CORNERS", "line": 9.5, "outcome": "OVER"})
    db.mark_verdict_scored("v:1", "CORNERS")
    db.save_outcome("v:1", 1, 1, stats={"corners_home": 6, "corners_away": 5})
    vh = ValueHunt(cfg, db, logging.getLogger("t"))
    txt = vh.build_digest()
    assert "Perf 7 j" in txt and "1/1 bons verdicts" in txt
    # un outcome sans compteurs ne compte pas dans la perf
    db.save_verdict("v:2", "CORNERS", "CONFIRM", 72.0, [],
                    {"market_key": "CORNERS", "line": 9.5, "outcome": "OVER"})
    db.mark_verdict_scored("v:2", "CORNERS")
    db.save_outcome("v:2", 1, 1)
    txt2 = vh.build_digest()
    assert "1/1 bons verdicts" in txt2
