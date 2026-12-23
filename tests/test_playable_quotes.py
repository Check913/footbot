# -*- coding: utf-8 -*-
"""Tests des cotes JOUABLES : les pseudo-books agreges (Max/Avg/Marathon) et
les cotes de cloture ne doivent jamais servir de cote de reference (best_quotes,
drift, falsifier), car ce ne sont pas des prix reellement disponibles.

Regression : db.best_quotes prenait le MAX sur TOUTES les lignes de quotes, y
compris les colonnes Max*/Avg* de football-data et les cotes (cloture) ; la
recommandation etait alors cotee a un prix inatteignable (EV/edge faux, fausse
diversite de bookmakers), le drift suivait une serie 'Max', et le falsifier
pouvait crier a la cote aberrante a cause du Max."""
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.agents.falsifier import FalsifierAgent
from footbot.agents.market import MarketAgent
from footbot.db import DB
from footbot.engine.market import is_ignored_book
from footbot.engine.selector import _drift_factor
from footbot.models import Match, Quote
from footbot.sources.fdata import FdataSource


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

    def lesson_weight(self, rule):
        return 1.0


def _match(mid="q:1", hours_delta=-3):
    ko = datetime.now(timezone.utc) + timedelta(hours=hours_delta)
    return Match(match_id=mid, source="fdata", kickoff_utc=ko, home="Arsenal",
                 away="Everton", home_norm="arsenal", away_norm="everton",
                 league="E0", league_label="Premier League", referee=None,
                 status="scheduled", alt_ids={})


def _q(mid, outcome, odds, book, market="1X2", line=None):
    return Quote(mid, market, line, outcome, odds, book, "fdata")


# ---------------- best_quotes : cotes reelles uniquement ----------------
def test_is_ignored_book_pseudo_and_closing():
    assert is_ignored_book("Max") and is_ignored_book("Avg") and is_ignored_book("Marathon")
    assert is_ignored_book("B365(cloture)") and is_ignored_book("Max (closing)")
    assert not is_ignored_book("B365") and not is_ignored_book("P") and not is_ignored_book("BFE")


def test_best_quotes_excludes_pseudo_books_and_closing(tmp_path):
    db = DB(str(tmp_path / "q1.sqlite3"))
    db.save_quotes([
        _q("q:1", "HOME", 2.00, "B365"),
        _q("q:1", "HOME", 2.05, "P"),
        _q("q:1", "HOME", 2.30, "Max"),          # pseudo-book le plus genereux
        _q("q:1", "HOME", 2.10, "Avg"),
        _q("q:1", "HOME", 2.40, "B365(cloture)"),  # cloture encore au-dessus
        _q("q:1", "HOME", 2.50, "Max (closing)"),
    ])
    bq = db.best_quotes("q:1")
    home = bq[("1X2", None, "HOME")]
    # la cote de reference est la meilleure cote REELLE (P @ 2.05), pas Max
    assert home["odds"] == 2.05
    assert home["bookmaker"] == "P"
    assert home["source"] == "fdata"


def test_best_quotes_drops_selection_with_only_pseudo_quotes(tmp_path):
    db = DB(str(tmp_path / "q2.sqlite3"))
    db.save_quotes([_q("q:2", "HOME", 2.30, "Max"),
                    _q("q:2", "HOME", 2.40, "B365(cloture)")])
    bq = db.best_quotes("q:2")
    # aucun prix jouable : la selection ne doit pas etre coteé par un agregat
    assert ("1X2", None, "HOME") not in bq


def test_best_quotes_from_fdata_csv_row_are_playable(tmp_path):
    row = {
        "B365H": "2.10", "B365D": "3.40", "B365A": "3.60",
        "BWH": "2.15", "BWD": "3.30", "BWA": "3.70",
        "MaxH": "2.25", "MaxD": "3.60", "MaxA": "3.90",
        "AvgH": "2.18", "AvgD": "3.35", "AvgA": "3.65",
        "B365CH": "2.30", "B365CD": "3.20", "B365CA": "3.80",
        "MaxCH": "2.40", "MaxCD": "3.30", "MaxCA": "3.90",
    }
    qs = FdataSource.quotes_from_row("row:1", row)
    db = DB(str(tmp_path / "q3.sqlite3"))
    db.save_quotes(qs)
    bq = db.best_quotes("row:1")
    home = bq[("1X2", None, "HOME")]
    assert home["bookmaker"] == "BW" and home["odds"] == 2.15
    # aucune cote de reference ne porte un label de cloture ou de pseudo-book
    for (mk, ln, out), v in bq.items():
        assert not is_ignored_book(v["bookmaker"]), (mk, out, v["bookmaker"])


# ---------------- drift : une seule serie de book REEL ----------------
def _h(book, odds, ts, outcome="HOME", market="1X2", line=None):
    return {"match_id": "d:1", "market_key": market, "line": line,
            "outcome": outcome, "decimal_odds": odds, "bookmaker": book,
            "source": "fdata", "fetched_at": ts}


def test_drift_factor_ignores_pseudo_and_closing_series():
    hist = []
    # serie Max (pseudo-book) qui s'allonge fortement : ne doit pas etre choisie
    for i, o in enumerate((2.50, 2.70, 2.90)):
        hist.append(_h("Max", o, "2026-12-01T0%d:00:00" % i))
    # serie B365 reelle, longueur 3, quasi stable
    for i, o in enumerate((2.10, 2.11, 2.12)):
        hist.append(_h("B365", o, "2026-12-01T0%d:00:00" % i))
    # serie de cloture plus longue (4 pts) : ne doit pas etre choisie non plus
    for i in range(4):
        hist.append(_h("B365(cloture)", 2.20 + 0.01 * i, "2026-12-01T0%d:00:00" % i))
    got = _drift_factor(hist, "1X2", None, "HOME")
    assert got is not None
    chg, npts = got
    assert npts == 3
    assert abs(chg - (2.12 - 2.10) / 2.10) < 1e-9


def test_market_agent_drift_ignores_pseudo_series(tmp_path):
    hist = []
    for i, o in enumerate((2.50, 2.70, 2.90)):
        hist.append(_h("Max", o, "2026-12-01T0%d:00:00" % i))
    for i, o in enumerate((2.30, 2.30, 2.30)):
        hist.append(_h("B365", o, "2026-12-01T0%d:00:00" % i))
    rec = SimpleNamespace(match_id="d:1", market_key="1X2", line=None,
                          outcome="HOME", model_prob=0.45)
    agent = MarketAgent(_Cfg({}), DB(str(tmp_path / "d1.sqlite3")),
                        logging.getLogger("t"), _Mem())
    out = agent.find(_match("d:1"), {"rec": rec, "best_quotes": {}, "odds_hist": hist})
    assert not any(f.kind == "drift" for f in out)


def test_market_agent_drift_does_not_mix_books(tmp_path):
    # deux books stables individuellement : le melange des deux (ancien code)
    # produisait un faux 'drift' de +12% en passant de B365 a P
    hist = []
    for i in range(3):
        hist.append(_h("B365", 2.50, "2026-12-01T0%d:00:00" % i))
        hist.append(_h("P", 2.80, "2026-12-01T0%d:00:00" % (i + 1)))
    rec = SimpleNamespace(match_id="d:2", market_key="1X2", line=None,
                          outcome="HOME", model_prob=0.45)
    db = DB(str(tmp_path / "d2.sqlite3"))
    agent = MarketAgent(_Cfg({}), db, logging.getLogger("t"), _Mem())
    out = agent.find(_match("d:2"), {"rec": rec, "best_quotes": {}, "odds_hist": hist})
    assert not any(f.kind == "drift" for f in out)


def test_market_agent_drift_on_real_shortening_series(tmp_path):
    # une vraie serie B365 qui se resserre de -6% -> finding 'drift' for
    hist = [_h("B365", o, "2026-12-01T0%d:00:00" % i)
            for i, o in enumerate((2.50, 2.42, 2.35))]
    rec = SimpleNamespace(match_id="d:3", market_key="1X2", line=None,
                          outcome="HOME", model_prob=0.45)
    agent = MarketAgent(_Cfg({}), DB(str(tmp_path / "d3.sqlite3")),
                        logging.getLogger("t"), _Mem())
    out = agent.find(_match("d:3"), {"rec": rec, "best_quotes": {}, "odds_hist": hist})
    drift = [f for f in out if f.kind == "drift"]
    assert len(drift) == 1 and drift[0].stance == "for"


# ---------------- falsifier : pas de fausse cote aberrante via Max ----------------
def test_falsifier_pick_quotes_excludes_pseudo_books(tmp_path):
    db = DB(str(tmp_path / "f1.sqlite3"))
    db.save_quotes([
        _q("f:1", "HOME", 2.08, "BW"),
        _q("f:1", "HOME", 2.10, "B365"),
        _q("f:1", "HOME", 2.12, "P"),
        _q("f:1", "HOME", 2.80, "Max"),           # pseudo-book tres genereux
        _q("f:1", "HOME", 2.30, "B365(cloture)"),
    ])
    agent = FalsifierAgent(_Cfg({}), db, logging.getLogger("t"), _Mem())
    rec = SimpleNamespace(match_id="f:1", market_key="1X2", line=None,
                          outcome="HOME", model_prob=0.45)
    vals = agent._pick_quotes(_match("f:1"), rec)
    assert sorted(vals) == [2.08, 2.10, 2.12]


def test_falsifier_no_odds_outlier_from_max_pseudo_book(tmp_path):
    db = DB(str(tmp_path / "f2.sqlite3"))
    db.save_quotes([
        _q("f:2", "HOME", 2.08, "BW"),
        _q("f:2", "HOME", 2.10, "B365"),
        _q("f:2", "HOME", 2.12, "P"),
        _q("f:2", "HOME", 2.80, "Max"),  # avant correctif : max > mediane*1.3 -> alerte
    ])
    agent = FalsifierAgent(_Cfg({}), db, logging.getLogger("t"), _Mem())
    rec = SimpleNamespace(match_id="f:2", market_key="1X2", line=None,
                          outcome="HOME", model_prob=0.45)
    now = datetime.now(timezone.utc)
    ctx = {"rec": rec, "now": now,
           "quotes_fetched_at": now.isoformat(),
           "n_hist_home": 10, "n_hist_away": 10,
           "completeness": 0.9, "best_quotes": {}, "odds_hist": [],
           "injuries": {}, "risks": []}
    out = agent.find(_match("f:2"), ctx)
    assert not any(f.kind == "odds_outlier" for f in out)


# ---------------- line-shopping : moyenne sur books reels seulement ----------------
def test_market_agent_line_shopping_ignores_pseudo_books(tmp_path):
    # 3 books reels au meme prix + un pseudo-book Max tres genereux : sans le
    # filtre, best/avg = 3.0/2.25 = +33% -> faux finding 'line_shopping'
    db = DB(str(tmp_path / "ls1.sqlite3"))
    from footbot.models import Quote as _Q
    db.save_quotes([_Q("ls:1", "1X2", None, "HOME", 2.00, b, "fdata")
                    for b in ("BW", "B365", "P")] +
                   [_Q("ls:1", "1X2", None, "HOME", 3.00, "Max", "fdata")])
    rec = SimpleNamespace(match_id="ls:1", market_key="1X2", line=None,
                          outcome="HOME", model_prob=0.45)
    agent = MarketAgent(_Cfg({}), db, logging.getLogger("t"), _Mem())
    out = agent.find(_match("ls:1"), {"rec": rec, "best_quotes": {}, "odds_hist": []})
    assert not any(f.kind == "line_shopping" for f in out)


def test_market_agent_line_shopping_real_book_detected(tmp_path):
    # vraie best cote > 6% au-dessus de la moyenne de 3 books reels -> finding
    db = DB(str(tmp_path / "ls2.sqlite3"))
    from footbot.models import Quote as _Q
    db.save_quotes([_Q("ls:2", "1X2", None, "HOME", 2.20, "P", "fdata"),
                    _Q("ls:2", "1X2", None, "HOME", 2.00, "BW", "fdata"),
                    _Q("ls:2", "1X2", None, "HOME", 2.00, "B365", "fdata")])
    rec = SimpleNamespace(match_id="ls:2", market_key="1X2", line=None,
                          outcome="HOME", model_prob=0.45)
    agent = MarketAgent(_Cfg({}), db, logging.getLogger("t"), _Mem())
    out = agent.find(_match("ls:2"), {"rec": rec, "best_quotes": {}, "odds_hist": []})
    assert any(f.kind == "line_shopping" for f in out)
