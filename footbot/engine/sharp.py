# -*- coding: utf-8 -*-
"""Lecture « sharp » du marche : no-vig Pinnacle comme ancre, mouvement des
cotes et score de suspicion d'integrite (match truque / piege a paris).

Trois briques, toutes calculees sur les cotes REELLEMENT stockees (table
quotes) et sur leur historique append-only (table odds_history) — aucune
donnee inventee :

1. ANCRE SHARP — `sharp_fair_from_quotes` / `select_anchor`
   Le 1X2/marches Pinnacle (book de reference : marges minimales, limites
   hautes, argent informe) sont de-vigues (power par defaut). Cette proba fair
   est l'estimation la plus fiable du « vrai » prix ; elle sert d'ancre au
   modele (shrinkage log-odds, `analysis.sharp_anchor_weight`, 0.35 par
   defaut) en PRIORITE sur le consensus multi-books (0.25) quand Pinnacle
   n'est pas cote. Effet : le modele ne peut plus s'ecarter du prix sharp que
   d'une fraction bornee -> moins d'EV fantomes.

2. MOUVEMENT — `odds_movement` / `consensus_drop`
   Serie par bookmaker REEL (pseudo-books Max/Avg et cotes de cloture exclus,
   aucun melange de books) : variation relative entre le premier et le dernier
   point ; et variation de la proba fair du consensus 1X2 entre le premier et
   le dernier snapshot.

3. SUSPICION D'INTEGRITE — `assess_integrity`
   Score 0..100 additif, signaux observables et ponderes (config `integrity.*`) :
   - championnat a risque (jeunes / reserves / amicaux / divisions obscures) ;
   - marche mince (aucun book sharp cote, ou couverture Pinnacle < 3 marches) ;
   - favori dont la cote s'allonge (>= 8%) : argent contre le favori ;
   - consensus 1X2 qui se retourne contre le favori (>= -4 pts) ;
   - divergence inter-books 1X2 (>= 4 pts) : les books ne s'accordent pas ;
   - marge Pinnacle 1X2 anormale (> 9%) ;
   - cotes hors bornes (<= 1.01 ou >= 1000, NaN).
   score >= integrity.block_score (60)  -> match BLOQUE (aucune reco, aucun
   combine ne peut l'utiliser) ; score >= integrity.warn_score (35) -> simple
   avertissement inscrit dans les risques de la reco.
"""
import math
from collections import defaultdict
from typing import Dict, List, Optional

from .market import (canonical_line, consensus_from_quotes, devig,
                     is_ignored_book)

_SIDES_1X2 = ("HOME", "DRAW", "AWAY")

# Mots-cles de championnats a risque (sous-chaines, insensibles a la casse).
# Eviter les mots ambigus (« conference » = Conference League, « national » seul).
DEFAULT_WATCH_LEAGUES = (
    "u17", "u18", "u19", "u20", "u21", "u23", "youth", "juniors",
    "reserve", "reserves", "friendly", "friendlies", "amical", "amicaux",
    "women", "feminin", "féminin", "femenino", "femminile",
    "liga 3", "serie d", "regionalliga", "oberliga", "eccellenza",
    "tercera", "preferente", "primera rfef", "primera federacion",
    "national league", "ii liga", "iii liga", "vysshaya", "pershaya",
    "k league 2", "j3 league", "usl league", "nisa",
)


def _book_match(name: str, prefix: str) -> bool:
    n = (name or "").strip().lower()
    p = (prefix or "").strip().lower()
    return bool(n and p and (n == p or n.startswith(p)))


def sharp_books(cfg) -> List[str]:
    """Books de reference (config analysis.sharp_books), par priorite."""
    raw = cfg.get("analysis.sharp_books", ["pinnacle"])
    if isinstance(raw, str):
        raw = [raw]
    return [str(x).strip().lower() for x in (raw or []) if str(x).strip()]


# ----------------------------------------------------------------------------
# 1. Ancre sharp
# ----------------------------------------------------------------------------
def sharp_fair_from_quotes(quotes, books=None, method: str = "power"):
    """Probabilites fair no-vig du (des) book(s) sharp, par ordre de priorite.

    Retourne ({(market_key, ligne_canonique, outcome): p}, nom_du_book) ou
    (None, None) si aucun book sharp n'est present dans les cotes."""
    for book in (books or ["pinnacle"]):
        sel = [q for q in (quotes or []) if _book_match(q.get("bookmaker"), book)]
        if not sel:
            continue
        fair = consensus_from_quotes(sel, method=method, min_books=1)
        if fair:
            return fair, book
    return None, None


def select_anchor(quotes, cfg) -> Dict:
    """Ancre du modele : Pinnacle no-vig en priorite (poids sharp_anchor_weight),
    repli sur le consensus multi-books (poids market_anchor_weight).

    Retourne {"anchor", "weight", "source" ("sharp:<book>"|"consensus"|None),
    "sharp_book"}. Ne leve jamais : en cas d'erreur, ancre absente."""
    out = {"anchor": None, "weight": 0.0, "source": None, "sharp_book": None}
    try:
        if not bool(cfg.get("analysis.anchor_enabled", True)):
            return out
        method = str(cfg.get("analysis.devig_method", "power"))
        sharp_w = float(cfg.get("analysis.sharp_anchor_weight", 0.35))
        if sharp_w > 0:
            fair, book = sharp_fair_from_quotes(quotes, sharp_books(cfg) or ["pinnacle"],
                                                method=method)
            if fair:
                out.update(anchor=fair, weight=sharp_w, source="sharp:" + book,
                           sharp_book=book)
                return out
        cons_w = float(cfg.get("analysis.market_anchor_weight", 0.25))
        if cons_w > 0:
            fair = consensus_from_quotes(
                quotes, method=method,
                min_books=int(cfg.get("analysis.market_anchor_min_books", 1)))
            if fair:
                out.update(anchor=fair, weight=cons_w, source="consensus")
    except Exception:
        return {"anchor": None, "weight": 0.0, "source": None, "sharp_book": None}
    return out


# ----------------------------------------------------------------------------
# 2. Lecture 1X2 : favori, marge, divergence, mouvement
# ----------------------------------------------------------------------------
def _fair_1x2_by_book(quotes, method: str = "power") -> Dict[str, Dict]:
    """{book: {"fair": {HOME,DRAW,AWAY}, "margin": overround}} pour les books
    reels complets en 1X2 (les trois issues cotees)."""
    per_book: Dict[str, Dict[str, float]] = defaultdict(dict)
    for q in quotes or []:
        if q.get("market_key") != "1X2":
            continue
        book = str(q.get("bookmaker") or "")
        if is_ignored_book(book):
            continue
        oc = q.get("outcome")
        if oc not in _SIDES_1X2:
            continue
        try:
            odds = float(q.get("decimal_odds") or 0)
        except (TypeError, ValueError):
            continue
        if odds > 1.0:
            per_book[book][oc] = odds
    out: Dict[str, Dict] = {}
    for book, od in per_book.items():
        if not all(s in od for s in _SIDES_1X2):
            continue
        fair = devig(od, method)
        if not fair:
            continue
        out[book] = {"fair": {o: float(fair[o]) for o in _SIDES_1X2},
                     "margin": sum(1.0 / od[o] for o in _SIDES_1X2) - 1.0}
    return out


def favorite_1x2(quotes, books=None, method: str = "power",
                 sharp_book: Optional[str] = None) -> Optional[Dict]:
    """Favori 1X2 = issue de proba fair la plus haute. Lu chez le book sharp
    s'il est complet, sinon chez le book complet le plus « sharp » (marge la
    plus basse). None si aucun book complet."""
    fb = _fair_1x2_by_book(quotes, method)
    if not fb:
        return None
    book = None
    if sharp_book and sharp_book in fb:
        book = sharp_book
    if book is None:
        for p in books or ():
            cand = [b for b in fb if _book_match(b, p)]
            if cand:
                book = cand[0]
                break
    if book is None:
        book = min(fb, key=lambda b: fb[b]["margin"])
    fair = fb[book]["fair"]
    oc = max(fair, key=lambda k: fair[k])
    return {"outcome": oc, "book": book, "fair_prob": round(fair[oc], 4),
            "margin": round(fb[book]["margin"], 4)}


def cross_book_divergence(fair_books: Dict[str, Dict]) -> Optional[float]:
    """Ecart max de proba fair 1X2 entre deux books reels (0..1). None si < 2 books."""
    books = list(fair_books.keys())
    if len(books) < 2:
        return None
    worst = 0.0
    for i in range(len(books)):
        for j in range(i + 1, len(books)):
            a, b = fair_books[books[i]]["fair"], fair_books[books[j]]["fair"]
            worst = max(worst, max(abs(a[o] - b[o]) for o in _SIDES_1X2))
    return worst


def _series(history, market_key: str, outcome: str, line=None) -> Dict[str, list]:
    """Series par bookmaker reel : {book: [(fetched_at, odds), ...] triees}."""
    by_book: Dict[str, list] = defaultdict(list)
    for r in history or []:
        if r.get("market_key") != market_key or r.get("outcome") != outcome:
            continue
        if is_ignored_book(r.get("bookmaker") or ""):
            continue
        rl = r.get("line")
        if (rl is None) != (line is None):
            continue
        if line is not None:
            try:
                if abs(float(rl) - float(line)) > 1e-9:
                    continue
            except (TypeError, ValueError):
                continue
        try:
            odds = float(r.get("decimal_odds") or 0)
        except (TypeError, ValueError):
            continue
        if odds <= 1.0:
            continue
        by_book[str(r.get("bookmaker") or "?")].append((str(r.get("fetched_at") or ""), odds))
    for b in by_book:
        by_book[b].sort(key=lambda t: t[0])
    return by_book


def odds_movement(history, market_key: str = "1X2", outcome: str = "HOME",
                  line=None, prefer_books=None, min_points: int = 2) -> Optional[Dict]:
    """Mouvement de la cote d'une issue entre le premier et le dernier point
    d'UNE serie de bookmaker reel. Priorite au book sharp s'il a assez de
    points, sinon la serie la plus longue. None si pas d'historique exploitable."""
    by_book = {b: s for b, s in _series(history, market_key, outcome, line).items()
               if len(s) >= max(2, int(min_points))}
    if not by_book:
        return None
    chosen = None
    for p in prefer_books or ():
        for b in by_book:
            if _book_match(b, p):
                chosen = b
                break
        if chosen:
            break
    if chosen is None:
        chosen = max(by_book, key=lambda b: len(by_book[b]))
    series = by_book[chosen]
    first, last = series[0][1], series[-1][1]
    if first <= 1.0:
        return None
    return {"book": chosen, "first": round(first, 3), "last": round(last, 3),
            "change": (last - first) / first, "n_points": len(series)}


def consensus_drop(history, outcome: str, method: str = "power",
                   min_snapshots: int = 2) -> Optional[Dict]:
    """Variation de la proba fair du consensus 1X2 pour une issue entre le
    premier et le dernier snapshot de odds_history (negatif = le marche
    s'eloigne de cette issue)."""
    snaps: Dict[str, list] = defaultdict(list)
    for r in history or []:
        if r.get("market_key") != "1X2":
            continue
        ts = str(r.get("fetched_at") or "")
        if ts:
            snaps[ts].append(r)
    if len(snaps) < max(2, int(min_snapshots)):
        return None
    times = sorted(snaps)
    f0 = consensus_from_quotes(snaps[times[0]], method=method, min_books=1)
    f1 = consensus_from_quotes(snaps[times[-1]], method=method, min_books=1)
    key = ("1X2", None, outcome)
    if not f0 or not f1 or key not in f0 or key not in f1:
        return None
    return {"from": round(f0[key], 4), "to": round(f1[key], 4),
            "change": f1[key] - f0[key], "n_snapshots": len(snaps)}


# ----------------------------------------------------------------------------
# 3. Score de suspicion d'integrite
# ----------------------------------------------------------------------------
def _f(cfg, key: str, default: float) -> float:
    try:
        v = cfg.get("integrity." + key, default)
        return float(default if v is None else v)
    except (TypeError, ValueError):
        return float(default)


def league_risk(league: Optional[str], league_label: Optional[str], cfg) -> Optional[str]:
    """Mot-cle de championnat a risque trouve dans le code ou le libelle."""
    words = cfg.get("integrity.watch_leagues", None)
    if words is None:
        words = DEFAULT_WATCH_LEAGUES
    text = (" %s %s " % (league or "", league_label or "")).lower()
    for w in words or []:
        wl = str(w).strip().lower()
        if wl and wl in text:
            return wl
    return None


def assess_integrity(quotes, history, league: Optional[str] = None,
                     league_label: Optional[str] = None, cfg=None) -> Dict:
    """Score de suspicion 0..100 + signaux detailles (voir docstring module)."""
    out = {"score": 0.0, "level": "faible", "blocked": False, "warn": False,
           "signals": [], "favorite": None, "fav_change": None, "fair_drop": None,
           "divergence": None, "margin": None, "n_books": 0, "n_markets": 0,
           "sharp": None}
    if cfg is None or not bool(cfg.get("integrity.enabled", True)):
        return out
    quotes = list(quotes or [])
    if not quotes:
        return out
    block = _f(cfg, "block_score", 60.0)
    warn = _f(cfg, "warn_score", 35.0)
    method = str(cfg.get("analysis.devig_method", "power"))
    books = sharp_books(cfg) or ["pinnacle"]
    signals: List[Dict] = []
    score = 0.0

    def add(code: str, weight: float, detail: str) -> None:
        nonlocal score
        w = float(weight)
        if w <= 0:
            return
        score += w
        signals.append({"code": code, "weight": round(w, 1), "detail": detail})

    real_books = sorted({str(q.get("bookmaker") or "") for q in quotes
                         if not is_ignored_book(q.get("bookmaker") or "")})
    out["n_books"] = len(real_books)
    sharp_book = None
    for b in real_books:
        if any(_book_match(b, p) for p in books):
            sharp_book = b
            break
    out["sharp"] = sharp_book
    sharp_markets = len({q.get("market_key") for q in quotes
                         if sharp_book and _book_match(q.get("bookmaker"), sharp_book)})
    out["n_markets"] = sharp_markets

    # 1. championnat a risque
    hit = league_risk(league, league_label, cfg)
    if hit:
        add("championnat_risque", _f(cfg, "w_league", 25.0),
            "championnat a risque (« %s » dans %s / %s)"
            % (hit, league or "?", league_label or "?"))

    # 2. marche mince : pas de book sharp, ou couverture sharp < 3 marches
    if sharp_book is None:
        add("marche_mince", _f(cfg, "w_thin", 15.0),
            "aucun book sharp cote (%d book(s) reel(s)) : pas d'ancre Pinnacle"
            % len(real_books))
    elif sharp_markets < 3:
        add("marche_mince", _f(cfg, "w_thin", 15.0) * 0.6,
            "couverture %s mince (%d marche(s))" % (sharp_book, sharp_markets))

    fair_books = _fair_1x2_by_book(quotes, method)

    # 3. marge Pinnacle 1X2 anormale
    if sharp_book is not None:
        fb = next((v for b, v in fair_books.items() if b == sharp_book), None)
        if fb is not None:
            margin = float(fb["margin"])
            out["margin"] = round(margin, 4)
            m_max = _f(cfg, "margin_max", 0.09)
            if margin > m_max:
                add("marge_anormale", _f(cfg, "w_margin", 10.0),
                    "marge %s 1X2 %.1f%% > %.1f%% (prix anormalement charge)"
                    % (sharp_book, margin * 100, m_max * 100))

    # 4. divergence inter-books
    div = cross_book_divergence(fair_books)
    if div is not None:
        out["divergence"] = round(div, 4)
        d_min = _f(cfg, "divergence_pts", 0.04)
        if div >= d_min:
            add("divergence_books", _f(cfg, "w_divergence", 20.0),
                "desaccord inter-books 1X2 : %.1f pts (>= %.1f)"
                % (div * 100, d_min * 100))

    # 5. cotes hors bornes (anomalie de donnees)
    bad = 0
    for q in quotes:
        try:
            o = float(q.get("decimal_odds"))
        except (TypeError, ValueError):
            bad += 1
            continue
        if not (o > 1.01 and o < 1000.0):
            bad += 1
    if bad:
        add("cotes_incoherentes", _f(cfg, "w_bad_odds", 20.0),
            "%d cote(s) hors bornes (<=1.01, >=1000 ou non numerique)" % bad)

    # 6. favori lache par le marche (derive de cote + retournement consensus)
    fav = favorite_1x2(quotes, books=books, method=method, sharp_book=sharp_book)
    if fav:
        out["favorite"] = fav
        mv = odds_movement(history, "1X2", fav["outcome"], None, prefer_books=books,
                           min_points=int(_f(cfg, "fav_min_points", 2)))
        if mv:
            out["fav_change"] = round(mv["change"], 4)
            thr = _f(cfg, "fav_drift_min", 0.08)
            if mv["change"] >= thr:
                add("favori_derive", _f(cfg, "w_fav_drift", 30.0),
                    "cote du favori %s allongee de %+.1f%% (%s %.2f -> %.2f, %d pts) "
                    ": l'argent va contre le favori"
                    % (fav["outcome"], mv["change"] * 100, mv["book"],
                       mv["first"], mv["last"], mv["n_points"]))
        drop = consensus_drop(history, fav["outcome"], method=method)
        if drop:
            out["fair_drop"] = round(drop["change"], 4)
            thr2 = _f(cfg, "steam_pts", 0.04)
            if drop["change"] <= -thr2:
                add("consensus_contre_favori", _f(cfg, "w_steam", 20.0),
                    "proba fair consensus du favori %s : %.0f%% -> %.0f%% (%+.0f pts, %d snapshots)"
                    % (fav["outcome"], drop["from"] * 100, drop["to"] * 100,
                       drop["change"] * 100, drop["n_snapshots"]))

    score = max(0.0, min(100.0, score))
    out["score"] = round(score, 1)
    out["signals"] = signals
    out["blocked"] = bool(score >= block)
    out["warn"] = bool(score >= warn)
    if score >= block + 20:
        out["level"] = "critique"
    elif score >= block:
        out["level"] = "elevee"
    elif score >= warn:
        out["level"] = "moderee"
    else:
        out["level"] = "faible"
    return out


def integrity_summary(integ: Optional[Dict]) -> str:
    """Resume lisible des signaux (pour logs, preuves, raisons NO-BET)."""
    if not integ or not integ.get("signals"):
        return "aucun signal"
    return "; ".join(s["detail"] for s in integ["signals"])


def integrity_payload(integ: Dict) -> Dict:
    """Version JSON-serialisable du resultat (preuve / kv analysis)."""
    return {
        "score": integ.get("score"),
        "level": integ.get("level"),
        "blocked": bool(integ.get("blocked")),
        "warn": bool(integ.get("warn")),
        "favorite": integ.get("favorite"),
        "fav_change": integ.get("fav_change"),
        "fair_drop": integ.get("fair_drop"),
        "divergence": integ.get("divergence"),
        "margin": integ.get("margin"),
        "n_books": integ.get("n_books"),
        "n_markets": integ.get("n_markets"),
        "sharp": integ.get("sharp"),
        "signals": list(integ.get("signals") or []),
    }
