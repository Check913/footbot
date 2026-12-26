# -*- coding: utf-8 -*-
"""Lecture sharp du marche : ancre Pinnacle no-vig, mouvement des cotes,
score de suspicion d'integrite (match truque / piege a paris)."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.config import Config
from footbot.engine.sharp import (assess_integrity, consensus_drop,
                                  cross_book_divergence, favorite_1x2,
                                  integrity_payload, integrity_summary,
                                  league_risk, odds_movement, select_anchor,
                                  sharp_books, sharp_fair_from_quotes)


def _q(book, outcome, odds, market="1X2", line=None, fetched_at="t1"):
    return {"match_id": "m:1", "market_key": market, "line": line,
            "outcome": outcome, "decimal_odds": odds, "bookmaker": book,
            "source": "test", "fetched_at": fetched_at}


def _clean_quotes():
    """3 books reels, 3 marches, prix coherents (aucun signal d'integrite)."""
    out = []
    for book, (h, d, a) in (("Pinnacle", (2.10, 3.40, 3.60)),
                            ("Bet365", (2.05, 3.50, 3.70)),
                            ("DraftKings", (2.08, 3.45, 3.65))):
        out += [_q(book, "HOME", h), _q(book, "DRAW", d), _q(book, "AWAY", a)]
        out += [_q(book, "OVER", 1.95, "TOTAL", 2.5),
                _q(book, "UNDER", 1.90, "TOTAL", 2.5)]
        out += [_q(book, "HOME", 1.95, "AH", -0.5),
                _q(book, "AWAY", 1.90, "AH", 0.5)]
    return out


def test_select_anchor_prefers_pinnacle():
    cfg = Config("absent.json")
    quotes = _clean_quotes()
    anch = select_anchor(quotes, cfg)
    assert anch["source"] == "sharp:pinnacle"
    assert anch["sharp_book"] == "pinnacle"
    assert abs(anch["weight"] - 0.35) < 1e-9
    assert ("1X2", None, "HOME") in anch["anchor"]
    # proba fair 1X2 de Pinnacle ~ 0.454 (2.10/3.40/3.60 de-vigues)
    assert 0.40 < anch["anchor"][("1X2", None, "HOME")] < 0.50


def test_select_anchor_falls_back_to_consensus():
    cfg = Config("absent.json")
    quotes = [q for q in _clean_quotes()
              if q["bookmaker"].lower() != "pinnacle"]
    anch = select_anchor(quotes, cfg)
    assert anch["source"] == "consensus"
    assert abs(anch["weight"] - 0.25) < 1e-9
    assert ("1X2", None, "HOME") in anch["anchor"]


def test_select_anchor_disabled(tmp_path):
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps({"analysis": {"anchor_enabled": False}}), encoding="utf-8")
    cfg = Config(str(p))
    anch = select_anchor(_clean_quotes(), cfg)
    assert anch["anchor"] is None
    assert anch["weight"] == 0.0
    assert anch["source"] is None


def test_sharp_fair_requires_sharp_book():
    quotes = [q for q in _clean_quotes()
              if q["bookmaker"].lower() != "pinnacle"]
    fair, book = sharp_fair_from_quotes(quotes, ["pinnacle"])
    assert fair is None and book is None
    fair, book = sharp_fair_from_quotes(_clean_quotes(), ["pinnacle"])
    assert book == "pinnacle"
    assert set(fair) == {("1X2", None, "HOME"), ("1X2", None, "DRAW"),
                         ("1X2", None, "AWAY"), ("TOTAL", 2.5, "OVER"),
                         ("TOTAL", 2.5, "UNDER"), ("AH", -0.5, "HOME"),
                         ("AH", -0.5, "AWAY")}


def test_sharp_books_default():
    cfg = Config("absent.json")
    assert sharp_books(cfg) == ["pinnacle"]


def test_favorite_1x2_returns_home():
    quotes = [_q("Pinnacle", "HOME", 1.90), _q("Pinnacle", "DRAW", 3.60),
              _q("Pinnacle", "AWAY", 4.50)]
    fav = favorite_1x2(quotes, books=["pinnacle"], sharp_book="Pinnacle")
    assert fav is not None
    assert fav["outcome"] == "HOME"
    assert fav["book"] == "Pinnacle"
    assert 0.47 < fav["fair_prob"] < 0.55


def test_cross_book_divergence():
    fb = {"A": {"fair": {"HOME": 0.48, "DRAW": 0.27, "AWAY": 0.25}},
          "B": {"fair": {"HOME": 0.44, "DRAW": 0.28, "AWAY": 0.28}}}
    assert abs(cross_book_divergence(fb) - 0.04) < 1e-9
    assert cross_book_divergence({"A": fb["A"]}) is None


def test_odds_movement_pinnacle_drift():
    hist = [
        {"market_key": "1X2", "outcome": "HOME", "line": None, "bookmaker": "Pinnacle",
         "decimal_odds": 2.00, "fetched_at": "2026-12-26T08:00:00"},
        {"market_key": "1X2", "outcome": "HOME", "line": None, "bookmaker": "Pinnacle",
         "decimal_odds": 2.40, "fetched_at": "2026-12-26T09:00:00"},
    ]
    mv = odds_movement(hist, "1X2", "HOME", None, prefer_books=["pinnacle"])
    assert mv is not None
    assert mv["book"] == "Pinnacle"
    assert abs(mv["change"] - 0.20) < 1e-9
    assert mv["n_points"] == 2
    # un seul point -> pas de mouvement mesurable
    assert odds_movement(hist[:1], "1X2", "HOME", None) is None


def test_consensus_drop_detects_market_move():
    hist = []
    for ts, (h, d, a) in (("t1", (2.00, 3.40, 4.00)), ("t2", (2.40, 3.20, 3.20))):
        for oc, o in (("HOME", h), ("DRAW", d), ("AWAY", a)):
            hist.append({"market_key": "1X2", "outcome": oc, "line": None,
                         "bookmaker": "Pinnacle", "decimal_odds": o, "fetched_at": ts})
    drop = consensus_drop(hist, "HOME")
    assert drop is not None
    assert drop["n_snapshots"] == 2
    assert drop["change"] < -0.04
    assert consensus_drop(hist[:3], "HOME") is None  # 1 seul snapshot


def test_league_risk_watch_words():
    cfg = Config("absent.json")
    assert league_risk("eng.u21", "Premier League U21", cfg) == "u21"
    assert league_risk("eng.1", "Premier League (ANG)", cfg) is None


def test_assess_integrity_clean_market_scores_zero():
    cfg = Config("absent.json")
    integ = assess_integrity(_clean_quotes(), [], league="eng.1",
                             league_label="Premier League (ANG)", cfg=cfg)
    assert integ["score"] == 0.0
    assert integ["blocked"] is False
    assert integ["warn"] is False
    assert integ["signals"] == []
    assert integ["sharp"] == "Pinnacle"
    assert integ["n_books"] == 3
    assert integ["n_markets"] == 3
    assert integrity_summary(integ) == "aucun signal"


def test_assess_integrity_blocks_suspicious_match():
    cfg = Config("absent.json")
    quotes = [_q("Pinnacle", "HOME", 1.90), _q("Pinnacle", "DRAW", 3.60),
              _q("Pinnacle", "AWAY", 4.50)]
    # Pinnacle 1.90 -> 2.20 (+15.8%) et consensus en chute (t2 2.20/3.4/3.6)
    hist = []
    for ts, (h, d, a) in (("t1", (1.90, 3.60, 4.50)), ("t2", (2.20, 3.40, 3.60))):
        for oc, o in (("HOME", h), ("DRAW", d), ("AWAY", a)):
            hist.append({"market_key": "1X2", "outcome": oc, "line": None,
                         "bookmaker": "Pinnacle", "decimal_odds": o, "fetched_at": ts})
    integ = assess_integrity(quotes, hist, league="bra.u21",
                             league_label="Brasileirao U21", cfg=cfg)
    codes = {s["code"] for s in integ["signals"]}
    assert codes == {"championnat_risque", "marche_mince", "favori_derive",
                     "consensus_contre_favori"}
    assert integ["favorite"]["outcome"] == "HOME"
    assert integ["fav_change"] >= 0.08
    assert integ["fair_drop"] <= -0.04
    assert integ["score"] >= 60.0
    assert integ["blocked"] is True
    assert integ["level"] in ("elevee", "critique")
    assert "favori" in integrity_summary(integ)
    # payload JSON-serialisable (preuve / kv analysis)
    pay = integrity_payload(integ)
    assert json.loads(json.dumps(pay))["blocked"] is True
    assert len(pay["signals"]) == 4


def test_integrity_summary_none():
    assert integrity_summary(None) == "aucun signal"
    assert integrity_summary({"signals": []}) == "aucun signal"
