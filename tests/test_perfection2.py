# -*- coding: utf-8 -*-
"""Tests des ajouts de la 2e passe : calibration par marche, CLV (cote prise
vs cloture), finding « steam » (mouvement du consensus de-vige) et Elo a K
adaptatif. Hors-ligne, DB isolee par test."""
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.agents.market import MarketAgent
from footbot.db import DB
from footbot.engine.calibration import Calibrator
from footbot.engine.elo import _adapt_k, compute_elos
from footbot.models import Match, MatchStats
from footbot.pipeline import Pipeline


class _Cfg(dict):
    def get(self, path, default=None):
        cur = self
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur


class _Mem:
    def agent_weight(self, name):
        return 0.8


def _match(mid, hours_delta):
    ko = datetime.now(timezone.utc) + timedelta(hours=hours_delta)
    return Match(match_id=mid, source="espn", kickoff_utc=ko, home="Arsenal",
                 away="Everton", home_norm="arsenal", away_norm="everton",
                 league="eng.1", league_label="Premier League", referee=None,
                 status="scheduled", alt_ids={})


def _insert_rec(db, match_id, outcome="HOME", odds=2.10, market="1X2", line=None):
    db.exec(
        """INSERT OR REPLACE INTO recommendations
           (match_id, market_key, line, selection, odds, model_prob, edge, ev,
            confidence, stake_units, payload, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (match_id, market, line, "test", odds, 0.60, 0.10, 0.15, 0.7, 1.0,
         '{"outcome": "%s"}' % outcome,
         datetime.now(timezone.utc).isoformat()))


# ---------------- calibration par marche ----------------
def test_calibration_market_specific_and_global_fallback(tmp_path):
    db = DB(str(tmp_path / "calib2.sqlite3"))
    c = Calibrator(db, alpha=10.0, min_n=4)
    # 1X2 : le modele se trompe -> doit etre tire vers le bas
    for _ in range(4):
        c.record(0.6, 0.0, "1X2")
    # TOTAL : le modele est bon -> doit etre tire vers le haut
    for _ in range(4):
        c.record(0.6, 1.0, "TOTAL")
    assert c.adjust(0.6, "1X2") < 0.5
    assert c.adjust(0.6, "TOTAL") > 0.7
    # marche sans observation : repli sur le bucket global (n=8, hits=4)
    q = c.adjust(0.6, "AH")
    assert abs(q - (4 + 10 * 0.6) / 18.0) < 1e-9
    # marche avec 1 seule observation (< min_n) : repli global aussi
    # (le record increment aussi le global : n=9, hits=4)
    c.record(0.6, 0.0, "BTTS")
    q2 = c.adjust(0.6, "BTTS")
    assert abs(q2 - (4 + 10 * 0.6) / 19.0) < 1e-9
    # le bucket global a bien ete alimente par les enregistrements par marche
    assert db.calib_bin(6)[0] == 9


# ---------------- schema / migration CLV ----------------
def test_recommendations_have_clv_columns(tmp_path):
    db = DB(str(tmp_path / "mig.sqlite3"))
    cols = {r["name"] for r in db.query("PRAGMA table_info(recommendations)")}
    assert "closing_odds" in cols and "clv" in cols
    # migration idempotente : rouvrir la base ne casse rien
    db2 = DB(str(tmp_path / "mig.sqlite3"))
    cols2 = {r["name"] for r in db2.query("PRAGMA table_info(recommendations)")}
    assert cols2 == cols


# ---------------- CLV au moment des resultats ----------------
class _Router:
    def result_all(self, m):
        return [("fdata", {"home_goals": 2, "away_goals": 1})]

    def result(self, m):
        return None, None


def _quote(db, mid, market, line, outcome, odds, book):
    db.exec(
        "INSERT OR REPLACE INTO quotes (match_id, market_key, line, outcome, "
        "decimal_odds, bookmaker, source, fetched_at) VALUES (?,?,?,?,?,?,?,?)",
        (mid, market, line, outcome, odds, book, "fdata",
         datetime.now(timezone.utc).isoformat()))


def test_results_update_records_clv(tmp_path):
    db = DB(str(tmp_path / "clv.sqlite3"))
    cfg = _Cfg({"timezone": "UTC", "agents": {"enabled": False},
                "calibration": {"alpha": 12.0, "min_n": 4}})
    db.upsert_match(_match("clv:1", -3))
    _insert_rec(db, "clv:1", odds=2.10)
    # cloture 1X2 de deux books : on retient la meilleure (1.95) -> 2.10/1.95-1
    _quote(db, "clv:1", "1X2", None, "HOME", 1.85, "B365(cloture)")
    _quote(db, "clv:1", "1X2", None, "HOME", 1.95, "BFE (closing)")
    # une autre issue a une cloture : ne doit pas etre melangee
    _quote(db, "clv:1", "1X2", None, "AWAY", 4.50, "B365(cloture)")
    # cote ouvrante (sans suffixe) : jamais utilisee comme cloture
    _quote(db, "clv:1", "1X2", None, "HOME", 2.30, "B365")
    pipe = Pipeline(cfg, db, logging.getLogger("t"), _Router())
    stats = pipe.results_update(datetime.now(timezone.utc))
    assert stats["recorded"] >= 1 and stats["clv"] == 1
    row = db.query("SELECT closing_odds, clv FROM recommendations WHERE match_id=?",
                   ("clv:1",))[0]
    assert abs(row["closing_odds"] - 1.95) < 1e-9
    assert abs(row["clv"] - (2.10 / 1.95 - 1.0)) < 1e-9
    s = db.clv_stats()
    assert s["n"] == 1 and s["beat"] == 1 and abs(s["avg"] - (2.10 / 1.95 - 1.0)) < 1e-9


def test_clv_ah_line_must_match(tmp_path):
    db = DB(str(tmp_path / "clvah.sqlite3"))
    db.upsert_match(_match("clv:ah", -3))
    # pari AWAY AH a la ligne +0.5 (handicap de l'equipe exterieure)
    _insert_rec(db, "clv:ah", outcome="AWAY", odds=1.90, market="AH", line=0.5)
    # cloture AWAY AH a l'AUTRE ligne (-0.5) -> ne doit pas etre retenue
    _quote(db, "clv:ah", "AH", -0.5, "AWAY", 1.80, "B365(cloture)")
    db.save_outcome("clv:ah", 1, 0)
    pipe = Pipeline(_Cfg({"timezone": "UTC", "agents": {"enabled": False}}),
                    db, logging.getLogger("t"), _Router())
    assert pipe._record_clv("clv:ah") == 0
    # la bonne ligne : mesuree
    _quote(db, "clv:ah", "AH", 0.5, "AWAY", 1.85, "B365(cloture)")
    assert pipe._record_clv("clv:ah") == 1
    row = db.query("SELECT clv FROM recommendations WHERE match_id=?", ("clv:ah",))[0]
    assert abs(row["clv"] - (1.90 / 1.85 - 1.0)) < 1e-9


# ---------------- agent marche : steam consensus ----------------
def _hist(mid, book, outcome, odds, ts, market="1X2", line=None):
    return {"match_id": mid, "market_key": market, "line": line,
            "outcome": outcome, "decimal_odds": odds, "bookmaker": book,
            "source": "fdata", "fetched_at": ts}


def _snap(mid, ts, home, draw, away, book="B365"):
    return [_hist(mid, book, "HOME", home, ts),
            _hist(mid, book, "DRAW", draw, ts),
            _hist(mid, book, "AWAY", away, ts)]


def test_market_agent_steam_follows_consensus_move(tmp_path):
    db = DB(str(tmp_path / "steam.sqlite3"))
    # cote domicile qui se raccourcit nettement entre t0 et t1 (2.50 -> 2.00)
    hist = _snap("s:1", "2026-12-01T10:00:00", 2.50, 3.40, 2.90)
    hist += _snap("s:1", "2026-12-01T16:00:00", 2.00, 3.40, 3.60)
    rec = SimpleNamespace(match_id="s:1", market_key="1X2", line=None,
                          outcome="HOME", model_prob=0.50)
    agent = MarketAgent(_Cfg({}), db, logging.getLogger("t"), _Mem())
    out = agent.find(_match("s:1", -3), {"rec": rec, "best_quotes": {},
                                         "odds_hist": hist})
    steam = [f for f in out if f.kind == "steam"]
    assert len(steam) == 1
    assert steam[0].stance == "for" and steam[0].weight > 0


def test_market_agent_no_steam_when_consensus_stable(tmp_path):
    db = DB(str(tmp_path / "steam2.sqlite3"))
    hist = _snap("s:2", "2026-12-01T10:00:00", 2.20, 3.40, 3.20)
    hist += _snap("s:2", "2026-12-01T16:00:00", 2.21, 3.40, 3.19)
    rec = SimpleNamespace(match_id="s:2", market_key="1X2", line=None,
                          outcome="HOME", model_prob=0.45)
    agent = MarketAgent(_Cfg({}), db, logging.getLogger("t"), _Mem())
    out = agent.find(_match("s:2", -3), {"rec": rec, "best_quotes": {},
                                         "odds_hist": hist})
    assert not any(f.kind == "steam" for f in out)


# ---------------- xG = 0.0 est une mesure ----------------
def test_xg_zero_is_not_missing():
    from footbot.engine.strength import _blend
    from footbot.pipeline import _blend_goals
    from footbot.sources.fdata import _to_xg
    # xg=0 : blend = (1-0.65)*2 = 0.70 (et non 2.0 comme si xG etait absent)
    assert abs(_blend(0.0, 2.0, 0.65) - 0.70) < 1e-9
    s = MatchStats(date="2026-11-01", league="TST", opponent_norm="x", is_home=True,
                   goals_for=2.0, goals_against=1.0, xg_for=0.0, xg_against=0.0)
    gf, ga = _blend_goals(s, 0.65)
    assert abs(gf - 0.70) < 1e-9 and abs(ga - 0.35) < 1e-9
    assert _to_xg("0") == 0.0 and _to_xg("1.8") == 1.8
    assert _to_xg("") is None and _to_xg("abc") is None
    # compteurs : 0 est une mesure (un score 0 doit resoudre le resultat)
    from footbot.sources.fdata import _to_count
    assert _to_count("0") == 0.0 and _to_count("3") == 3.0
    assert _to_count("") is None and _to_count("-1") is None


# ---------------- fdata : AH cloture lu et etiquete ----------------
def test_fdata_ah_closing_read_and_labeled():
    from footbot.engine.market import consensus_from_quotes
    from footbot.sources.fdata import FdataSource
    row = {"Div": "E0", "HomeTeam": "A", "AwayTeam": "B",
           "AHh": "-0.5", "AHCh": "-0.75",
           "B365AHH": "1.95", "B365AHA": "1.90",
           "B365CAHH": "2.02", "B365CAHA": "1.88"}
    qs = FdataSource.quotes_from_row("fd:x", row)
    ah = {(q.line, q.outcome, q.bookmaker): q.decimal_odds
          for q in qs if q.market_key == "AH"}
    assert ah[(-0.5, "HOME", "B365")] == 1.95
    assert ah[(0.5, "AWAY", "B365")] == 1.90
    assert ah[(-0.75, "HOME", "B365(cloture)")] == 2.02
    assert ah[(0.75, "AWAY", "B365(cloture)")] == 1.88
    # le consensus live ignore les cotes de cloture
    cons = consensus_from_quotes([
        {"market_key": q.market_key, "line": q.line, "outcome": q.outcome,
         "decimal_odds": q.decimal_odds, "bookmaker": q.bookmaker} for q in qs])
    assert ("AH", -0.5, "HOME") in cons
    assert ("AH", -0.75, "HOME") not in cons


# ---------------- fdata : la decouverte respecte les divisions configurees ----------------
def test_fdata_discovery_respects_divisions(tmp_path):
    from datetime import date as _date
    from footbot.sources.fdata import FdataSource
    today = _date.today()
    dmy = today.strftime("%d/%m/%Y")
    csv_text = (
        "Div,Date,Time,HomeTeam,AwayTeam\n"
        f"E0,{dmy},20:00,Arsenal,Everton\n"
        f"SC1,{dmy},19:45,Ayr,Morton\n"
        f"G1,{dmy},18:00,Olympiakos,AEK\n")

    class _F:
        def get(self, url, kind=None, respect_robots=False):
            return SimpleNamespace(status=200, text=csv_text)

    db = DB(str(tmp_path / "fddiv.sqlite3"))
    ad = FdataSource(_Cfg({"sources": {"fdata": {"divisions": ["E0"]}}}),
                     _F(), db, logging.getLogger("t"))
    out = ad.fetch_day_matches(today)
    assert [m.home_norm for m in out] == ["arsenal"]
    # liste vide = aucune restriction : toutes les lignes du jour
    ad2 = FdataSource(_Cfg({"sources": {"fdata": {"divisions": []}}}),
                      _F(), db, logging.getLogger("t"))
    assert len(ad2.fetch_day_matches(today)) == 3


# ---------------- fdata : les cotes de cloture sont persistees pour le CLV ----------------
def test_fdata_result_persists_closing_odds_and_clv(tmp_path):
    from datetime import date as _date
    from footbot.sources.fdata import FdataSource

    d = _date(2026, 12, 21)
    csv_text = (
        "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,"
        "B365H,B365D,B365A,B365CH,B365CD,B365CA,"
        "B365AHH,B365AHA,AHh,AHCh,B365CAHH,B365CAHA\n"
        f"E0,{d.strftime('%d/%m/%Y')},20:00,Arsenal,Everton,2,0,"
        "1.85,3.50,4.20,1.80,3.60,4.50,"
        "1.95,1.90,-0.75,-0.75,2.03,1.88\n")

    class _F:
        def get(self, url, kind=None, respect_robots=False):
            return SimpleNamespace(status=200, text=csv_text)

    db = DB(str(tmp_path / "fdclv2.sqlite3"))
    ad = FdataSource(_Cfg({"sources": {"fdata": {"divisions": ["E0"]}}}),
                     _F(), db, logging.getLogger("t"))
    m = Match(match_id="fd:E0#2026-12-21#arsenal#everton", source="fdata",
              kickoff_utc=datetime(d.year, d.month, d.day, 20, 0, tzinfo=timezone.utc),
              home="Arsenal", away="Everton", home_norm="arsenal",
              away_norm="everton", league="E0", league_label="Premier League",
              referee=None, status="scheduled", alt_ids={})
    res = ad.fetch_result(m)
    assert res == {"home_goals": 2.0, "away_goals": 0.0}
    rows = db.query("SELECT market_key, line, outcome, bookmaker, decimal_odds "
                    "FROM quotes WHERE match_id=?", (m.match_id,))
    assert rows, "les cotes de cloture doivent etre persistees"
    assert all(("(cloture)" in r["bookmaker"]) or ("(closing)" in r["bookmaker"])
               for r in rows)
    cl = {(r["market_key"], r["line"], r["outcome"]): r["decimal_odds"] for r in rows}
    assert cl[("1X2", None, "HOME")] == 1.80
    assert cl[("AH", -0.75, "HOME")] == 2.03
    # les colonnes d'ouverture du CSV de saison n'ecrasent pas les cotes live
    assert not any(r["bookmaker"] == "B365" for r in rows)

    # CLV : reco prise a 1.90 sur 1X2 HOME -> cloture 1.80 -> +5.6%
    _insert_rec(db, m.match_id, outcome="HOME", odds=1.90, market="1X2", line=None)
    pipe = Pipeline(_Cfg({"timezone": "UTC", "agents": {"enabled": False}}),
                    db, logging.getLogger("t"), _Router())
    assert pipe._record_clv(m.match_id) == 1
    row = db.query("SELECT closing_odds, clv FROM recommendations WHERE match_id=?",
                   (m.match_id,))[0]
    assert abs(row["closing_odds"] - 1.80) < 1e-9
    assert abs(row["clv"] - (1.90 / 1.80 - 1.0)) < 1e-9


# ---------------- Elo : K adaptatif ----------------
def test_elo_adaptive_k_new_teams(tmp_path):
    assert _adapt_k(0) == 1.5 and _adapt_k(20) == 1.0
    db = DB(str(tmp_path / "eloadapt.sqlite3"))
    for t, opp, gf, ga, home in (("new", "old", 2.0, 0.0, True),
                                 ("old", "new", 0.0, 2.0, False)):
        db.save_team_stats(t, [MatchStats(date="2026-11-01", league="TST",
                                          opponent_norm=opp, is_home=home,
                                          goals_for=gf, goals_against=ga)])
    fixed = compute_elos(db, adaptive=False)
    adapt = compute_elos(db, adaptive=True)
    # meme match : le K adaptatif amplifie l'ecart quand un camp a peu de matchs
    assert abs(adapt["new"][0] - 1500.0) > abs(fixed["new"][0] - 1500.0)
