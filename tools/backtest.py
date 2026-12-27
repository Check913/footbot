#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backtest walk-forward du bot FootBot sur les CSV de saison football-data.co.uk.

But : rejouer la chaine d'analyse de production (profils de force -> lambdas ->
matrice de score Poisson/Dixon-Coles -> probabilites de marche -> select_best
avec ancrage marche) sur des saisons terminees, SANS aucune fuite du futur, pour
calibrer :
  - market_anchor_weight  (poids du consensus marche de-vigue dans le modele)
  - form_half_life_days   (decroissance temporelle des profils d'equipe)
  - devig_method          (proportional | power | shin)
et mesurer :
  - log-loss / Brier 1X2 du modele (seul / ancre) vs consensus ouverture / cloture ;
  - ROI a mise plate 1u (et ROI pondere Kelly) au seuil EV du selecteur ;
  - CLV : cote prise vs meilleure cote de cloture (formule de _record_clv) et
    cote prise vs probabilite fair de cloture (consensus de-vigue).

Principes (alignes sur la production) :
  - Walk-forward STRICT par date : pour les matchs du jour J, les profils
    n'utilisent que les matchs de date < J. Les matchs du jour J ne sont ajoutes
    aux historiques qu'apres evaluation de la journee (pas de fuite intra-jour).
  - Profils : footbot.engine.strength.build_profiles(..., half_life_days=,
    xg_weight=), moyennes de ligue footbot.pipeline.league_means, lambdas
    footbot.pipeline._lambdas (meme code que la prod).
  - Elo interne : memes regles que footbot.engine.elo.compute_elos (base 1500,
    K adaptatif, facteur d'ecart de buts, avantage terrain elo_hfa) mais mis a
    jour de facon walk-forward (les matchs du jour J sont integres apres
    evaluation), puis blend via pipeline._blend_elo si les deux equipes ont au
    moins elo_min_games matchs. Elo externe et croisement non modelises.
  - Cotes : FdataSource.quotes_from_row sur le CSV de saison. Les colonnes sans
    suffixe (ouverture) servent de prix jouable (meilleure cote d'ouverture
    parmi les VRAIS bookmakers ; les pseudo-books Max/Avg sont des agregats et
    sont exclus, comme dans le consensus de prod). Les colonnes *C (cloture)
    ne servent QUE de reference CLV.
  - Selection : footbot.engine.selector.select_best inchange (mêmes portes
    EV/edge/plausibilite/historique et meme Kelly), completeness fixee a 1.0.

Limites assumees (documentees dans le JSON) :
  - NON modelises par rapport a la prod : Elo externe et croisement, absences,
    arbitre, multi-sources, drift de cotes (impossible sur un seul snapshot),
    conscience/agents. La calibration bayesienne est simulee en walk-forward
    avec --calibrate (memes regles que le Calibrator de prod, alimentee par
    les seuls picks emis) ou --calibrate-all (alimentee par TOUTES les
    predictions du modele, fiabilite intrinseque).
  - Les CSV 2425 et 2526 n'ont pas de colonnes xG (football-data ne les fournit
    qu'a partir de 2627) : xg_weight n'agit que sur les matchs qui ont du xG.
  - Les cotes d'ouverture peuvent etre plus molles que les cotes live de la prod
    (collecte plusieurs jours avant le coup d'envoi) : le ROI mesure est celui
    de la strategie "prendre l'ouverture au meilleur book", pas du live.

Exemples :
  python tools/backtest.py
  python tools/backtest.py --divisions E0,SP1 --out data/backtest_e0_sp1.json
  python tools/backtest.py --devig power,proportional,shin --half-lives 0,120,240
  python tools/backtest.py --seasons 2526,2627 --eval-seasons 2526,2627 --bets-out data/bets.json
"""
import argparse
import csv
import io
import json
import math
import os
import statistics
import sys
import urllib.request
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from footbot.config import DEFAULTS, _deep_merge
from footbot.engine.elo import _adapt_k, _gd_factor, supremacy
from footbot.engine.goals import (build_score_matrix, market_probs_from_matrix,
                                  split_quarter)
from footbot.engine.market import (anchor_prob, canonical_line,
                                   consensus_from_quotes, is_ignored_book)
from footbot.engine.props import PropsModel
from footbot.engine.selector import _model_prob, _props_prob, select_best
from footbot.engine.strength import TeamProfile, build_profiles
from footbot.models import Match, MatchStats
from footbot.normalize import league_label, norm_team
from footbot.pipeline import (_blend_elo, _hit_of, _lambdas, _league_of,
                              league_means)
from footbot.sources.fdata import (BASE, FdataSource, _to_count, _to_xg,
                                   kickoff_utc, parse_fdata_date, season_code)

SEASON_URL = BASE + "/mmz4281/{season}/{div}.csv"
ONE_X2 = ("HOME", "DRAW", "AWAY")
OUTCOME_IDX = {"HOME": 0, "DRAW": 1, "AWAY": 2}
DEVIG_METHODS = ("power", "proportional", "shin")


# =========================================================================
# configuration
# =========================================================================
class Cfg(dict):
    """Config minimale a chemins pointes, compatible avec select_best."""

    def get(self, path, default=None):
        cur = self
        for part in str(path).split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur


def make_cfg(overrides: Optional[dict] = None) -> Cfg:
    d = _deep_merge(DEFAULTS, {"analysis": dict(overrides or {})})
    return Cfg(d)


def _split_list(s) -> List[str]:
    return [x.strip() for x in str(s or "").split(",") if x.strip()]


def prev_season(code: str) -> str:
    """Saison precedente d'un code football-data : '2627' -> '2526'."""
    code = str(code).strip()
    start = int(code[:2])
    prev = (start - 1) % 100
    return f"{prev:02d}{(prev + 1) % 100:02d}"


def default_seasons(today: Optional[date] = None) -> Tuple[List[str], List[str]]:
    """(saisons a charger, saisons evaluees) par defaut : les 3 dernieres
    saisons, la plus ancienne servant de warm-up d'historique."""
    cur = season_code(today)
    prev = prev_season(cur)
    prev2 = prev_season(prev)
    return [prev2, prev, cur], [prev, cur]


# =========================================================================
# lecture CSV + cotes
# =========================================================================
def _rows(text: str) -> List[Dict[str, str]]:
    """Parse un CSV football-data (BOM UTF-8 retire, lignes sans equipes ignorees)."""
    rdr = csv.DictReader(io.StringIO((text or "").lstrip("\ufeff")))
    out: List[Dict[str, str]] = []
    for r in rdr:
        clean = {(k or "").lstrip("\ufeff").strip(): (v or "") for k, v in r.items()}
        if clean.get("Div") and clean.get("HomeTeam") and clean.get("AwayTeam"):
            out.append(clean)
    return out


def fetch_csv_text(season: str, div: str, cache_dir: str, refresh: bool = False) -> str:
    """Telecharge (ou lit en cache) mmz4281/{season}/{div}.csv."""
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, f"{season}_{div}.csv")
    if not refresh and os.path.isfile(path) and os.path.getsize(path) > 0:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    url = SEASON_URL.format(season=season, div=div)
    req = urllib.request.Request(url, headers={"User-Agent": "footbot-backtest/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:  # suit les redirections
        raw = resp.read()
    text = raw.decode("utf-8", errors="replace")
    if "HomeTeam" not in text[:4000]:
        raise RuntimeError(f"reponse inattendue (CSV ?) pour {url}")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(tmp, path)
    return text


def _is_closing_book(name: str) -> bool:
    n = (name or "").strip().lower()
    return ("cloture" in n) or ("cloture" in n.encode("ascii", "ignore").decode()) \
        or ("clôture" in n) or ("closing" in n)


def split_quotes(quotes) -> Tuple[list, list]:
    """Separe cotes d'ouverture et cotes de cloture (suffixe (cloture)/(closing))."""
    opening, closing = [], []
    for q in quotes or []:
        (closing if _is_closing_book(q.bookmaker) else opening).append(q)
    return opening, closing


def best_quotes_from_opening(quotes) -> Dict[Tuple[str, Optional[float], str], dict]:
    """Meilleure cote d'ouverture par (marche, ligne, issue) parmi les VRAIS
    bookmakers (pseudo-books Max/Avg exclus). Meme forme que db.best_quotes."""
    out: Dict[Tuple[str, Optional[float], str], dict] = {}
    for q in quotes or []:
        if is_ignored_book(q.bookmaker):
            continue
        line = round(float(q.line), 2) if q.line is not None else None
        key = (q.market_key, line, q.outcome)
        odds = float(q.decimal_odds)
        cur = out.get(key)
        if cur is None or odds > float(cur["odds"]):
            out[key] = {"market_key": q.market_key, "line": line, "outcome": q.outcome,
                        "odds": odds, "bookmaker": q.bookmaker, "source": q.source}
    return out


def consensus_quotes(quotes, strip_closing_label: bool = False) -> List[dict]:
    """Transforme des Quote en dicts pour consensus_from_quotes. Pour la cloture,
    retire le suffixe (cloture)/(closing) pour que le consensus ne l'ignore pas
    (les pseudo-books restent filtres par is_ignored_book en aval)."""
    out: List[dict] = []
    for q in quotes or []:
        book = q.bookmaker or ""
        if strip_closing_label:
            book = (book.replace("(cloture)", "").replace("(closing)", "")
                    .replace("(clôture)", "").strip())
        out.append({"market_key": q.market_key, "line": q.line, "outcome": q.outcome,
                    "decimal_odds": float(q.decimal_odds), "bookmaker": book})
    return out


def closing_best_from_quotes(quotes) -> Dict[Tuple[str, Optional[float], str], float]:
    """Meilleure cote de cloture par (marche, ligne, issue), tous books confondus
    (miroir de pipeline._record_clv qui prend le max des cotes de cloture)."""
    out: Dict[Tuple[str, Optional[float], str], float] = {}
    for q in quotes or []:
        line = round(float(q.line), 2) if q.line is not None else None
        key = (q.market_key, line, q.outcome)
        odds = float(q.decimal_odds)
        if odds > out.get(key, 0.0):
            out[key] = odds
    return out


def total_lines_from_quotes(best_quotes) -> List[float]:
    quoted = sorted({round(float(l), 2) for (k, l, o) in best_quotes
                     if k == "TOTAL" and l is not None})
    return sorted(set(quoted) | {1.5, 2.5, 3.5})


def ah_lines_from_quotes(best_quotes) -> List[float]:
    quoted = sorted({round(float(l), 2) for (k, l, o) in best_quotes
                     if k == "AH" and l is not None})
    return sorted(set(quoted) | {-l for l in quoted}
                  | {-1.0, -0.5, -0.25, 0.0, 0.25, 0.5, 1.0})


# =========================================================================
# reglement des paris (mise 1u, lignes en quart reglees en deux demi-mises)
# =========================================================================
def settle_units(market_key: str, line, outcome: str, hg: float, ag: float,
                 odds: float) -> Optional[float]:
    """Profit net en unites pour 1 unite misee, regle sur le score final.
    Retourne None si le marche n'est pas reglable avec les buts."""
    try:
        hg, ag, odds = float(hg), float(ag), float(odds)
    except (TypeError, ValueError):
        return None
    if odds <= 1.0:
        return None
    if market_key == "1X2":
        if abs(hg - ag) < 1e-9:
            won = outcome == "DRAW"
        elif hg > ag:
            won = outcome == "HOME"
        else:
            won = outcome == "AWAY"
        return (odds - 1.0) if won else -1.0
    if market_key == "BTTS":
        both = hg > 0 and ag > 0
        return (odds - 1.0) if ((outcome == "YES") == both) else -1.0
    if line is None:
        return None
    c = float(line)
    if market_key in ("TOTAL", "TEAM_TOTAL_HOME", "TEAM_TOTAL_AWAY"):
        if outcome not in ("OVER", "UNDER"):
            return None
        if market_key == "TOTAL":
            value = hg + ag
        elif market_key == "TEAM_TOTAL_HOME":
            value = hg
        else:
            value = ag
        over = outcome == "OVER"
        profit = 0.0
        for sub, w in split_quarter(c):
            if abs(value - sub) < 1e-9:
                profit += 0.0                      # push sur la sous-ligne
            elif (value > sub) if over else (value < sub):
                profit += w * (odds - 1.0)
            else:
                profit -= w
        return profit
    if market_key == "AH":
        if outcome not in ("HOME", "AWAY"):
            return None
        # la ligne portee par la cote est le handicap de l'equipe pariee
        diff = (hg - ag) if outcome == "HOME" else (ag - hg)
        profit = 0.0
        for sub, w in split_quarter(c):
            margin = diff + sub
            if margin > 1e-9:
                profit += w * (odds - 1.0)
            elif margin < -1e-9:
                profit -= w
        return profit
    return None


# =========================================================================
# chargement des matchs
# =========================================================================
@dataclass
class RowMatch:
    season: str
    div: str
    day: date
    home: str
    away: str
    home_norm: str
    away_norm: str
    hg: float
    ag: float
    match: Match
    stats_home: MatchStats
    stats_away: MatchStats
    best_quotes: Dict[Tuple[str, Optional[float], str], dict] = field(default_factory=dict)
    anchors: Dict[str, Dict[str, Dict[tuple, float]]] = field(default_factory=dict)
    closing_best: Dict[Tuple[str, Optional[float], str], float] = field(default_factory=dict)


def parse_row_match(row: Dict[str, str], div: str, season: str,
                    devigs=("power",)) -> Optional[RowMatch]:
    """Construit un RowMatch a partir d'une ligne de CSV de saison.
    Retourne None si le match n'est pas joue (FTHG/FTAG absents) ou sans date.
    Si devigs est vide, les cotes ne sont pas parsees (warm-up seulement)."""
    if not isinstance(row, dict):
        return None
    d = parse_fdata_date(row.get("Date", ""))
    if not d:
        return None
    home = (row.get("HomeTeam") or "").strip()
    away = (row.get("AwayTeam") or "").strip()
    hn, an = norm_team(home), norm_team(away)
    if not hn or not an:
        return None
    hg, ag = _to_count(row.get("FTHG")), _to_count(row.get("FTAG"))
    if hg is None or ag is None:
        return None                                   # match non joue
    ref = (row.get("Referee") or "").strip() or None
    hs = MatchStats(
        date=d.isoformat(), league=div, opponent_norm=an, is_home=True,
        goals_for=hg, goals_against=ag,
        xg_for=_to_xg(row.get("HxG")), xg_against=_to_xg(row.get("AxG")),
        shots_for=_to_count(row.get("HS")), shots_against=_to_count(row.get("AS")),
        sot_for=_to_count(row.get("HST")), sot_against=_to_count(row.get("AST")),
        corners_for=_to_count(row.get("HC")), corners_against=_to_count(row.get("AC")),
        yellows=_to_count(row.get("HY")), opp_yellows=_to_count(row.get("AY")),
        reds=_to_count(row.get("HR")), opp_reds=_to_count(row.get("AR")),
        referee=ref)
    as_ = MatchStats(
        date=d.isoformat(), league=div, opponent_norm=hn, is_home=False,
        goals_for=ag, goals_against=hg,
        xg_for=_to_xg(row.get("AxG")), xg_against=_to_xg(row.get("HxG")),
        shots_for=_to_count(row.get("AS")), shots_against=_to_count(row.get("HS")),
        sot_for=_to_count(row.get("AST")), sot_against=_to_count(row.get("HST")),
        corners_for=_to_count(row.get("AC")), corners_against=_to_count(row.get("HC")),
        yellows=_to_count(row.get("AY")), opp_yellows=_to_count(row.get("HY")),
        reds=_to_count(row.get("AR")), opp_reds=_to_count(row.get("HR")),
        referee=ref)
    mid = f"fd:{div}#{d.isoformat()}#{hn}#{an}"
    m = Match(match_id=mid, source="fdata",
              kickoff_utc=kickoff_utc(row.get("Date", ""), row.get("Time")),
              home=home, away=away, home_norm=hn, away_norm=an,
              league=div, league_label=league_label(div), referee=ref,
              alt_ids={"fdata": f"{div}#{d.isoformat()}#{hn}#{an}"})
    best_quotes: Dict[Tuple[str, Optional[float], str], dict] = {}
    anchors: Dict[str, Dict[str, Dict[tuple, float]]] = {}
    closing_best: Dict[Tuple[str, Optional[float], str], float] = {}
    if devigs:
        quotes = FdataSource.quotes_from_row(mid, row)
        opening, closing = split_quotes(quotes)
        best_quotes = best_quotes_from_opening(opening)
        closing_best = closing_best_from_quotes(closing)
        cq_open = consensus_quotes(opening)
        cq_close = consensus_quotes(closing, strip_closing_label=True)
        for method in devigs:
            anchors[method] = {
                "open": consensus_from_quotes(cq_open, method=method, min_books=1),
                "close": consensus_from_quotes(cq_close, method=method, min_books=1),
            }
    return RowMatch(season=season, div=div, day=d, home=home, away=away,
                    home_norm=hn, away_norm=an, hg=hg, ag=ag, match=m,
                    stats_home=hs, stats_away=as_, best_quotes=best_quotes,
                    anchors=anchors, closing_best=closing_best)


def load_dataset(seasons: List[str], divisions: List[str], cache_dir: str,
                 eval_seasons=None, devigs=("power",), refresh: bool = False,
                 log=None) -> List[RowMatch]:
    """Charge tous les matchs joues des saisons/divisions demandees, tries par
    date. Les cotes ne sont parsees que pour les saisons evaluees."""
    if log is None:
        log = lambda *a, **k: None   # noqa: E731
    eval_set = set(eval_seasons) if eval_seasons is not None else None
    out: List[RowMatch] = []
    for season in seasons:
        for div in divisions:
            text = fetch_csv_text(season, div, cache_dir, refresh=refresh)
            raw = _rows(text)
            in_eval = (eval_set is None) or (season in eval_set)
            n_ok = 0
            for row in raw:
                rm = parse_row_match(row, div, season,
                                     devigs=devigs if in_eval else ())
                if rm is not None:
                    out.append(rm)
                    n_ok += 1
            log(f"  {div} {season}: {len(raw)} lignes -> {n_ok} matchs joues"
                f"{'' if in_eval else ' (warm-up, sans cotes)'}")
    out.sort(key=lambda r: (r.day, r.div, r.home_norm, r.away_norm))
    return out


# =========================================================================
# passe modele (walk-forward)
# =========================================================================
@dataclass
class ModelRecord:
    rm: RowMatch
    probs: Dict
    props: PropsModel
    n_home: int
    n_away: int
    lambda_home: float
    lambda_away: float
    elo_weight: float = 0.0
    n_elo_home: int = 0
    n_elo_away: int = 0


def _update_elo(elos: Dict[str, float], played: Dict[str, int],
                home: str, away: str, hg: float, ag: float,
                k: float = 24.0, base: float = 1500.0, hfa: float = 65.0,
                adaptive: bool = True) -> None:
    """Meme regle de mise a jour que elo.compute_elos (zero-sum, K adaptatif,
    facteur d'ecart de buts), appliquee de facon walk-forward."""
    eh = elos.get(home, base)
    ea = elos.get(away, base)
    expect_h = 1.0 / (1.0 + 10.0 ** ((ea - (eh + hfa)) / 400.0))
    actual = 1.0 if hg > ag else (0.5 if hg == ag else 0.0)
    k_eff = k
    if adaptive:
        k_eff = k * max(_adapt_k(played.get(home, 0)), _adapt_k(played.get(away, 0)))
    delta = k_eff * _gd_factor(int(abs(hg - ag))) * (actual - expect_h)
    elos[home] = eh + delta
    elos[away] = ea - delta
    played[home] = played.get(home, 0) + 1
    played[away] = played.get(away, 0) + 1


def run_model_pass(matches: List[RowMatch], eval_seasons, xg_weight: float,
                   half_life_days: float, cfg, elo_weight: float = 0.0,
                   elo_k: float = 24.0, elo_hfa: float = 65.0,
                   elo_min_games: int = 3,
                   elo_adaptive: bool = True) -> List[ModelRecord]:
    """Rejoue les dates dans l'ordre. Pour chaque date, les profils sont
    construits sur les matchs STRICTEMENT anterieurs, puis les matchs evalues
    sont modelises, puis TOUS les matchs du jour sont ajoutes aux historiques
    (et l'Elo interne est mis a jour) apres evaluation."""
    histories: Dict[str, List[MatchStats]] = defaultdict(list)
    by_day: Dict[date, List[RowMatch]] = defaultdict(list)
    for rm in matches:
        by_day[rm.day].append(rm)
    eval_set = set(eval_seasons)
    hf = float(cfg.get("analysis.home_adv_factor", 1.15))
    rho = float(cfg.get("analysis.rho_dixon_coles", -0.05))
    ref_w = float(cfg.get("analysis.referee_weight", 0.55))
    profiles: Dict[str, TeamProfile] = {}
    league_of: Dict[str, str] = {}
    means: Dict[str, Dict[str, float]] = {}
    elos: Dict[str, float] = {}
    played: Dict[str, int] = {}
    records: List[ModelRecord] = []
    for d in sorted(by_day):
        day = by_day[d]
        if any(rm.season in eval_set for rm in day):
            league_of = _league_of(histories)
            means = league_means(histories, league_of, xg_weight)
            profiles = build_profiles(histories, league_of, xg_weight=xg_weight,
                                      half_life_days=half_life_days) if histories else {}
        for rm in day:
            if rm.season not in eval_set:
                continue
            home_p = profiles.get(rm.home_norm) or TeamProfile(name=rm.home_norm)
            away_p = profiles.get(rm.away_norm) or TeamProfile(name=rm.away_norm)
            lg = league_of.get(rm.home_norm, rm.div)
            lh, la = _lambdas(home_p, away_p, lg, means, hf)
            nh = played.get(rm.home_norm, 0)
            na = played.get(rm.away_norm, 0)
            if elo_weight > 0 and nh >= elo_min_games and na >= elo_min_games:
                sup = supremacy(elos.get(rm.home_norm, 1500.0),
                                elos.get(rm.away_norm, 1500.0), hfa=elo_hfa)
                lh, la = _blend_elo(lh, la, sup, elo_weight)
            matrix = build_score_matrix(lh, la, rho=rho)
            probs = market_probs_from_matrix(
                matrix,
                total_lines=total_lines_from_quotes(rm.best_quotes),
                ah_lines=ah_lines_from_quotes(rm.best_quotes))
            props = PropsModel(home_p, away_p, referee=None, referee_weight=ref_w)
            records.append(ModelRecord(
                rm=rm, probs=probs, props=props,
                n_home=home_p.n, n_away=away_p.n,
                lambda_home=lh, lambda_away=la,
                elo_weight=elo_weight, n_elo_home=nh, n_elo_away=na))
        # les matchs du jour ne rejoignent les historiques / l'Elo qu'APRES evaluation
        for rm in day:
            histories[rm.home_norm].append(rm.stats_home)
            histories[rm.away_norm].append(rm.stats_away)
            _update_elo(elos, played, rm.home_norm, rm.away_norm, rm.hg, rm.ag,
                        k=elo_k, hfa=elo_hfa, adaptive=elo_adaptive)
    return records


# =========================================================================
# evaluation calibration 1X2
# =========================================================================
def _true_1x2(hg: float, ag: float) -> str:
    if hg > ag:
        return "HOME"
    if hg < ag:
        return "AWAY"
    return "DRAW"


def _logloss_brier(rows) -> Tuple[Optional[float], Optional[float], int]:
    """rows : liste de (p_vec[3], idx_reel). Retourne (logloss, brier, n)."""
    n = len(rows)
    if n == 0:
        return None, None, 0
    ll = br = 0.0
    for p, idx in rows:
        p = [min(1.0 - 1e-9, max(1e-9, float(x))) for x in p]
        ll += -math.log(p[idx])
        br += sum((p[k] - (1.0 if k == idx else 0.0)) ** 2 for k in range(3))
    return ll / n, br / n, n


# =========================================================================
# temperature scaling (recalibration de la matrice)
# =========================================================================
def _temp_cat(vals, t: float):
    """Temperature scaling d'une loi categorique : p_i^(1/t) renormalise.
    t > 1 aplatit (corrige la surconfiance), t < 1 durcit ; t == 1 -> identite."""
    if abs(float(t) - 1.0) < 1e-12:
        return list(vals)
    inv = 1.0 / float(t)
    pw = [max(float(v), 1e-15) ** inv for v in vals]
    s = sum(pw)
    return [v / s for v in pw] if s > 0 else list(vals)


def temp_probs(probs: Dict, t: float) -> Dict:
    """Recalibration par temperature de TOUS les marches du modele (1X2, BTTS,
    TOTAL, TEAM_TOTAL_HOME/AWAY, AH) : p' ~ p^(1/t). Le PUSH (TOTAL, TEAM_TOTAL,
    AH) est une issue a part entiere du 3-way, la masse poussee reste coherente.
    t == 1 renvoie le dict d'origine (aucune modification)."""
    if not probs or t is None or abs(float(t) - 1.0) < 1e-12:
        return probs
    out = dict(probs)
    p1 = probs.get("1X2")
    if p1:
        v = _temp_cat([p1["HOME"], p1["DRAW"], p1["AWAY"]], t)
        out["1X2"] = {"HOME": v[0], "DRAW": v[1], "AWAY": v[2]}
    pbt = probs.get("BTTS")
    if pbt:
        v = _temp_cat([pbt["YES"], pbt["NO"]], t)
        out["BTTS"] = {"YES": v[0], "NO": v[1]}
    for mk in ("TOTAL", "TEAM_TOTAL_HOME", "TEAM_TOTAL_AWAY"):
        tab_in = probs.get(mk)
        if not tab_in:
            continue
        tab = {}
        for line, node in tab_in.items():
            v = _temp_cat([node.get("OVER", 0.0), node.get("UNDER", 0.0),
                           node.get("PUSH", 0.0)], t)
            tab[line] = {"OVER": v[0], "UNDER": v[1], "PUSH": v[2]}
        out[mk] = tab
    ah_in = probs.get("AH")
    if ah_in:
        tab = {}
        for line, node in ah_in.items():
            new = {}
            for side in ("HOME", "AWAY"):
                d = node.get(side) or {}
                w = float(d.get("WIN", 0.0))
                pu = float(d.get("PUSH", 0.0))
                lose = max(0.0, 1.0 - w - pu)
                v = _temp_cat([w, pu, lose], t)
                new[side] = {"WIN": v[0], "PUSH": v[1]}
            tab[line] = new
        out["AH"] = tab
    return out


def evaluate_1x2(records: List[ModelRecord], anchor_weight: float, devig: str,
                 min_hist: int, temperature: float = 1.0) -> dict:
    """Log-loss / Brier 1X2 sur les matchs matures (historique >= min_hist des
    deux cotes) : modele seul, modele ancre (vecteur renormalise apres ancrage),
    consensus ouverture et consensus cloture (references de marche).
    temperature : recalibration p^(1/t) du 1X2 avant ancrage (1 = aucune)."""
    model_rows, anch_rows, open_rows, close_rows = [], [], [], []
    for rec in records:
        if rec.n_home < min_hist or rec.n_away < min_hist:
            continue
        rm = rec.rm
        idx = OUTCOME_IDX[_true_1x2(rm.hg, rm.ag)]
        p_raw = [float(rec.probs["1X2"][o]) for o in ONE_X2]
        if abs(float(temperature) - 1.0) >= 1e-12:
            p_raw = _temp_cat(p_raw, temperature)
        model_rows.append((p_raw, idx))
        anc = rm.anchors.get(devig) or {}
        q_open = anc.get("open") or {}
        q_close = anc.get("close") or {}
        p_open = [q_open.get(("1X2", None, o)) for o in ONE_X2]
        p_close = [q_close.get(("1X2", None, o)) for o in ONE_X2]
        if anchor_weight > 0 and all(x is not None for x in p_open):
            p_a = [anchor_prob(p_raw[i], p_open[i], anchor_weight) for i in range(3)]
            s = sum(p_a)
            p_a = [x / s for x in p_a] if s > 0 else p_raw
        else:
            p_a = p_raw
        anch_rows.append((p_a, idx))
        if all(x is not None for x in p_open):
            open_rows.append(([float(x) for x in p_open], idx))
        if all(x is not None for x in p_close):
            close_rows.append(([float(x) for x in p_close], idx))
    lm, bm, n = _logloss_brier(model_rows)
    la_, ba, _ = _logloss_brier(anch_rows)
    lo, bo, no = _logloss_brier(open_rows)
    lc, bc, nc = _logloss_brier(close_rows)
    return {
        "n": n,
        "n_open": no,
        "n_close": nc,
        "logloss": {"model": lm, "anchored": la_, "open": lo, "close": lc},
        "brier": {"model": bm, "anchored": ba, "open": bo, "close": bc},
    }


# =========================================================================
# passe de selection + paris
# =========================================================================
@dataclass
class Bet:
    day: str
    season: str
    div: str
    match: str
    score: str
    market_key: str
    line: Optional[float]
    outcome: str
    selection: str
    odds: float
    bookmaker: str
    model_prob: float
    ev: float
    edge: float
    stake_units: float
    profit: float
    clv_price: Optional[float]
    clv_fair: Optional[float]


class WalkForwardCalibrator:
    """Calibration bayesienne Beta-Binomial EN MEMOIRE, memes regles que
    footbot.engine.calibration.Calibrator de production : bucket = int(p*10)
    borne a 0..9, par marche avec repli sur le bucket global quand
    l'echantillon du marche < min_n, adjust(p) = (hits + alpha*p) / (n + alpha)
    (inchangé si n < min_n). Sert a simuler en walk-forward l'effet de la
    calibration de prod dans le backtest (--calibrate)."""

    def __init__(self, alpha: float = 12.0, min_n: int = 4):
        self.alpha = float(alpha)
        self.min_n = int(min_n)
        self._global: Dict[int, List[float]] = {}
        self._market: Dict[Tuple[str, int], List[float]] = {}

    @staticmethod
    def bin_of(p: float) -> int:
        return min(9, max(0, int(float(p) * 10)))

    def _get(self, b: int, market: Optional[str] = None):
        if market is not None:
            v = self._market.get((market, b))
            if v:
                return (v[0], v[1])
        v = self._global.get(b)
        return (v[0], v[1]) if v else None

    def adjust(self, p: float, market: Optional[str] = None) -> float:
        p = min(0.99, max(0.01, float(p)))
        b = self.bin_of(p)
        st = self._get(b, market)
        if market is not None and st is not None and st[0] < self.min_n:
            g = self._get(b)
            if g is not None and g[0] > st[0]:
                st = g
        if st is None or st[0] < self.min_n:
            return p
        n, hits = st
        return min(0.99, max(0.01, (hits + self.alpha * p) / (n + self.alpha)))

    def record(self, p: float, hit: float, market: Optional[str] = None) -> None:
        b = self.bin_of(p)
        cell = self._global.setdefault(b, [0, 0.0])
        cell[0] += 1
        cell[1] += float(hit)
        if market is not None:
            cell = self._market.setdefault((market, b), [0, 0.0])
            cell[0] += 1
            cell[1] += float(hit)


def run_select_pass(records: List[ModelRecord], cfg, anchor_weight: float,
                    devig: str, calibrate: bool = False,
                    calibrate_all: bool = False,
                    temperature: float = 1.0) -> List[Bet]:
    """Rejoue select_best (code de prod inchange) pour un poids d'ancrage donne,
    regle chaque pari sur le score final et calcule les CLV. Avec `calibrate`,
    un WalkForwardCalibrator est passe a select_best (comme le calibrator de
    prod) et alimente apres chaque pari regle avec la proba finalement
    publiee (pick.model_prob) et le hit reel (_hit_of), strictement dans
    l'ordre des matchs (aucune fuite du futur).

    Avec `calibrate_all` (implique calibrate), la calibration est alimentee
    avec TOUTES les predictions du modele pour le match — chaque candidat
    (market_key, line, outcome) de best_quotes, avec sa proba BRUTE
    (_model_prob / _props_prob, celle que adjust() recoit avant ancrage et
    avant calibration) et le hit reel — au lieu des seuls picks emis. C'est
    la "fiabilite intrinseque" du modele ; le sous-ensemble des picks emis
    est biaise puisque choisi par le modele lui-meme.

    Avec `temperature` (p^(1/t) sur tous les marches, cf. temp_probs), la
    matrice est aplatie (t > 1) ou durcie (t < 1) AVANT select_best ; t = 1.0
    laisse le code de prod strictement inchange."""
    min_hist = int(cfg.get("analysis.min_history_matches", 6))
    calib = None
    if calibrate or calibrate_all:
        calib = WalkForwardCalibrator(
            alpha=float(cfg.get("calibration.alpha", 12.0)),
            min_n=int(cfg.get("calibration.min_n", 4)))
    bets: List[Bet] = []
    for rec in records:
        rm = rec.rm
        pick = None
        probs_used = (temp_probs(rec.probs, temperature)
                      if abs(float(temperature) - 1.0) >= 1e-12 else rec.probs)
        if rec.n_home >= min_hist and rec.n_away >= min_hist:
            anchor = None
            if anchor_weight > 0:
                anchor = (rm.anchors.get(devig) or {}).get("open")
            _analysis, pick = select_best(
                rm.match, None, probs_used, rec.props, rm.best_quotes, cfg,
                completeness=1.0, risks=[], missing=[], evidence=[],
                n_history_home=rec.n_home, n_history_away=rec.n_away,
                calibrator=calib, odds_hist=None, extra_conf=0.0,
                market_anchor=anchor, anchor_weight=anchor_weight)
        if calib is not None and calibrate_all:
            # fiabilite intrinseque : toutes les predictions du match, apres
            # select_best (donc sans que ce match n'influence sa propre
            # selection), avant regulation du pick
            for (mkey, line, outcome) in sorted(rm.best_quotes):
                p_raw = _model_prob(probs_used, mkey, line, outcome)
                if p_raw is None:
                    p_raw = _props_prob(rec.props, mkey, line, outcome)
                if p_raw is None:
                    continue
                hit = _hit_of(mkey, line, outcome, rm.hg, rm.ag)
                if hit is None:
                    continue
                calib.record(float(p_raw), float(hit), mkey)
        if pick is None:
            continue
        profit = settle_units(pick.market_key, pick.line, pick.outcome,
                              rm.hg, rm.ag, pick.odds)
        if profit is None:
            continue
        if calib is not None and not calibrate_all:
            hit = _hit_of(pick.market_key, pick.line, pick.outcome, rm.hg, rm.ag)
            if hit is not None:
                calib.record(pick.model_prob, float(hit), pick.market_key)
        line_r = round(float(pick.line), 2) if pick.line is not None else None
        close_best = rm.closing_best.get((pick.market_key, line_r, pick.outcome))
        clv_price = (pick.odds / close_best - 1.0) if (close_best and close_best > 1.0) else None
        clv_fair = None
        qc = ((rm.anchors.get(devig) or {}).get("close") or {}).get(
            (pick.market_key,
             canonical_line(pick.market_key, pick.line, pick.outcome),
             pick.outcome))
        if qc is not None:
            clv_fair = float(pick.odds) * float(qc) - 1.0
        bets.append(Bet(
            day=rm.day.isoformat(), season=rm.season, div=rm.div,
            match=rm.match.label(), score=f"{int(round(rm.hg))}-{int(round(rm.ag))}",
            market_key=pick.market_key, line=pick.line, outcome=pick.outcome,
            selection=pick.selection, odds=float(pick.odds),
            bookmaker=pick.bookmaker, model_prob=float(pick.model_prob),
            ev=float(pick.ev), edge=float(pick.edge),
            stake_units=float(pick.stake_units), profit=float(profit),
            clv_price=clv_price, clv_fair=clv_fair))
    return bets


def _avg(vals):
    vals = [v for v in vals if v is not None]
    return (sum(vals) / len(vals)) if vals else None


def _r(x, nd: int = 5):
    return round(x, nd) if x is not None else None


def _se(vals) -> Optional[float]:
    if len(vals) < 2:
        return None
    return statistics.stdev(vals) / math.sqrt(len(vals))


def summarize_bets(bets: List[Bet], ev_buckets=()) -> dict:
    n = len(bets)
    profits = [b.profit for b in bets]
    profit = sum(profits)
    stakes = sum(b.stake_units for b in bets)
    kelly_profit = sum(b.profit * b.stake_units for b in bets)
    clv_p = [b.clv_price for b in bets if b.clv_price is not None]
    clv_f = [b.clv_fair for b in bets if b.clv_fair is not None]
    by_market = {}
    for mk in sorted({b.market_key for b in bets}):
        sub = [b for b in bets if b.market_key == mk]
        sp = sum(x.profit for x in sub)
        by_market[mk] = {
            "n": len(sub),
            "profit": round(sp, 4),
            "roi": _r(sp / len(sub)) if sub else None,
            "avg_ev": _r(_avg([x.ev for x in sub])),
            "avg_clv_price": _r(_avg([x.clv_price for x in sub if x.clv_price is not None])),
            "clv_price_pos_rate": _r(_avg([1.0 if x.clv_price > 0 else 0.0
                                           for x in sub if x.clv_price is not None])),
        }
    by_ev = {}
    for t in ev_buckets:
        sub = [b for b in bets if b.ev >= float(t) - 1e-12]
        sp = sum(x.profit for x in sub)
        by_ev[f"{float(t):g}"] = {
            "n": len(sub),
            "profit": round(sp, 4),
            "roi": _r(sp / len(sub)) if sub else None,
            "roi_se": _r(_se([x.profit for x in sub])),
        }
    return {
        "n_bets": n,
        "profit": round(profit, 4),
        "roi": _r(profit / n) if n else 0.0,
        "roi_se": _r(_se(profits)),
        "kelly_profit_units": round(kelly_profit, 4),
        "kelly_roi": _r(kelly_profit / stakes) if stakes > 0 else None,
        "wins": sum(1 for p in profits if p > 1e-9),
        "losses": sum(1 for p in profits if p < -1e-9),
        "pushes": sum(1 for p in profits if abs(p) <= 1e-9),
        "avg_ev": _r(_avg([b.ev for b in bets])),
        "n_clv_price": len(clv_p),
        "avg_clv_price": _r(_avg(clv_p)),
        "clv_price_pos_rate": _r(_avg([1.0 if v > 0 else 0.0 for v in clv_p])),
        "n_clv_fair": len(clv_f),
        "avg_clv_fair": _r(_avg(clv_f)),
        "clv_fair_pos_rate": _r(_avg([1.0 if v > 0 else 0.0 for v in clv_f])),
        "by_market": by_market,
        "by_ev_bucket": by_ev,
    }


# =========================================================================
# affichage
# =========================================================================
def _fmt(x, nd: int = 4) -> str:
    return "n/a" if x is None else f"{x:.{nd}f}"


def _pct(x, nd: int = 1) -> str:
    return "n/a" if x is None else f"{100.0 * x:+.{nd}f}%"


def _format_block(res: dict) -> str:
    m = res["metrics"]
    b = res["bets"]
    ll = m["logloss"]
    br = m["brier"]
    lines = [
        f"\n[{res['half_life_days']:g}j xg={res['xg_weight']:g} elo={res.get('elo_weight', 0):g}"
        f" devig={res['devig']} w={res['anchor_weight']:g}"
        f" T={res.get('temperature', 1.0):g}]",
        f"  1X2 n={m['n']} log-loss modele={_fmt(ll['model'])} -> ancre={_fmt(ll['anchored'])}"
        f" | ouverture={_fmt(ll['open'])} (n={m['n_open']})"
        f" | cloture={_fmt(ll['close'])} (n={m['n_close']})",
        f"      Brier   modele={_fmt(br['model'])} -> ancre={_fmt(br['anchored'])}"
        f" | ouverture={_fmt(br['open'])} | cloture={_fmt(br['close'])}",
        f"  paris n={b['n_bets']} profit={b['profit']:+.2f}u ROI={_pct(b['roi'])}"
        f" (se {_pct(b['roi_se'])}) | EV moy={_pct(b['avg_ev'])}"
        f" | CLV prix={_pct(b['avg_clv_price'])} (n={b['n_clv_price']})"
        f" | CLV fair={_pct(b['avg_clv_fair'])} (n={b['n_clv_fair']})",
    ]
    if b["by_market"]:
        parts = [f"{k} n={v['n']} ROI={_pct(v['roi'])}"
                 for k, v in b["by_market"].items()]
        lines.append("  marches: " + " | ".join(parts))
    if b["by_ev_bucket"]:
        parts = [f"EV>={k} n={v['n']} ROI={_pct(v['roi'])}"
                 for k, v in b["by_ev_bucket"].items()]
        lines.append("  seuils: " + " | ".join(parts))
    return "\n".join(lines)


def format_table(results: List[dict]) -> str:
    rows = sorted(
        results,
        key=lambda r: (r["metrics"]["logloss"]["anchored"] is None,
                       r["metrics"]["logloss"]["anchored"]
                       if r["metrics"]["logloss"]["anchored"] is not None else 9.0))
    header = ("half_life  xgw elo  devig         w    T      n  ll_mode  ll_anc  ll_open"
              " ll_close Brier_a  bets    ROI     se    CLVp    CLVf")
    out = ["", "=== Synthese (triee par log-loss 1X2 ancre) ===", header, "-" * len(header)]

    def num(x, d=4, w=7):
        return ("n/a" if x is None else f"{x:.{d}f}").rjust(w)

    def pc(x, w=7):
        return ("n/a" if x is None else f"{100.0 * x:+.1f}").rjust(w)

    for r in rows:
        ll = r["metrics"]["logloss"]
        br = r["metrics"]["brier"]
        b = r["bets"]
        out.append(
            f"{r['half_life_days']:>9g} {r['xg_weight']:>4g} {r.get('elo_weight', 0):>3g}"
            f"  {r['devig']:<12}"
            f" {r['anchor_weight']:>5g} {r.get('temperature', 1.0):>4g} {r['metrics']['n']:>5d}"
            f" {num(ll['model'])} {num(ll['anchored'])} {num(ll['open'])} {num(ll['close'])}"
            f" {num(br['anchored'])} {b['n_bets']:>5d}"
            f" {pc(b['roi'])} {pc(b['roi_se'])} {pc(b['avg_clv_price'])} {pc(b['avg_clv_fair'])}")
    return "\n".join(out)


def _write_json(path: str, obj) -> None:
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, default=str)


# =========================================================================
# CLI
# =========================================================================
def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Backtest walk-forward FootBot sur les CSV de saison football-data.co.uk",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument("--divisions", default="E0",
                   help="codes fdata separes par des virgules (ex. E0,SP1)")
    p.add_argument("--seasons", default=None,
                   help="saisons a charger (ex. 2425,2526,2627) ; defaut: 3 dernieres")
    p.add_argument("--eval-seasons", default=None,
                   help="saisons evaluees ; defaut: les 2 dernieres (ou toutes si --seasons fourni)")
    p.add_argument("--csv-dir", default=os.path.join(ROOT, "data", "backtest_cache"),
                   help="cache local des CSV de saison")
    p.add_argument("--refresh", action="store_true", help="forcer le re-telechargement")
    p.add_argument("--devig", default="power",
                   help="power | proportional | shin (liste separee par des virgules)")
    p.add_argument("--half-lives", default="0,120,240",
                   help="half_life_days a tester (liste)")
    p.add_argument("--xg-weights", default="0.65", help="xg_weight a tester (liste)")
    p.add_argument("--anchor-weights", default="0,0.15,0.25,0.4",
                   help="market_anchor_weight a tester (liste)")
    p.add_argument("--elo-weights", default="0,0.4",
                   help="analysis.elo_weight a tester (liste ; 0 = sans Elo)")
    p.add_argument("--elo-k", type=float,
                   default=float(DEFAULTS["analysis"].get("elo_k", 24.0)))
    p.add_argument("--elo-hfa", type=float,
                   default=float(DEFAULTS["analysis"].get("elo_hfa", 65.0)))
    p.add_argument("--elo-min-games", type=int,
                   default=int(DEFAULTS["analysis"].get("elo_min_games", 3)))
    p.add_argument("--min-ev", type=float, default=float(DEFAULTS["analysis"]["min_ev"]))
    p.add_argument("--min-edge", type=float, default=float(DEFAULTS["analysis"]["min_edge"]))
    p.add_argument("--max-edge", type=float,
                   default=float(DEFAULTS["analysis"]["max_edge_plausible"]))
    p.add_argument("--max-prob", type=float,
                   default=float(DEFAULTS["analysis"]["max_prob_plausible"]))
    p.add_argument("--min-history", type=int,
                   default=int(DEFAULTS["analysis"]["min_history_matches"]))
    p.add_argument("--ev-buckets", default="0.03,0.05,0.08",
                   help="seuils EV pour le detail ROI par seuil (liste)")
    p.add_argument("--calibrate", action="store_true",
                   help="simuler la calibration bayesienne de prod en walk-forward "
                        "(Calibrator : alpha=calibration.alpha, min_n=calibration.min_n ; "
                        "alimentee par les seuls picks emis, comme la prod)")
    p.add_argument("--calibrate-all", action="store_true",
                   help="comme --calibrate, mais la calibration est alimentee par "
                        "TOUTES les predictions du modele (tous candidats cotes, "
                        "proba brute avant ancrage) : fiabilite intrinseque")
    p.add_argument("--temps", default="1.0",
                   help="temperature scaling p^(1/t) de la matrice (liste ; "
                        "t > 1 aplatit / corrige la surconfiance, 1 = aucune)")
    p.add_argument("--out", default=None, help="fichier JSON de synthese")
    p.add_argument("--bets-out", default=None, help="fichier JSON des paris detailles")
    p.add_argument("--quiet", action="store_true")
    return p


def parse_args(argv=None):
    p = build_arg_parser()
    a = p.parse_args(argv)
    a.divisions = [x.upper() for x in _split_list(a.divisions)]
    if not a.divisions:
        p.error("--divisions vide")
    explicit_seasons = a.seasons is not None
    if explicit_seasons:
        a.seasons = _split_list(a.seasons)
    else:
        a.seasons, auto_eval = default_seasons()
        if a.eval_seasons is None:
            a.eval_seasons = auto_eval
    if a.eval_seasons is None:
        a.eval_seasons = list(a.seasons)
    else:
        a.eval_seasons = _split_list(a.eval_seasons)
    missing = [s for s in a.eval_seasons if s not in a.seasons]
    if missing:
        p.error(f"--eval-seasons {missing} absent(s) de --seasons {a.seasons}")
    a.devig = [x.lower() for x in _split_list(a.devig)]
    if not a.devig or any(x not in DEVIG_METHODS for x in a.devig):
        p.error(f"--devig doit valoir {DEVIG_METHODS}")
    for name in ("half_lives", "xg_weights", "anchor_weights", "elo_weights",
                 "ev_buckets", "temps"):
        try:
            setattr(a, name, [float(x) for x in _split_list(getattr(a, name))])
        except ValueError:
            p.error(f"--{name.replace('_', '-')} doit etre une liste de nombres")
    if not a.half_lives or not a.xg_weights or not a.anchor_weights or not a.elo_weights:
        p.error("listes --half-lives / --xg-weights / --anchor-weights / --elo-weights vides")
    if not a.temps or any(t <= 0 for t in a.temps):
        p.error("--temps doit etre une liste de nombres > 0")
    return a


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    args = parse_args(argv)
    cfg = make_cfg({
        "min_ev": args.min_ev,
        "min_edge": args.min_edge,
        "max_edge_plausible": args.max_edge,
        "max_prob_plausible": args.max_prob,
        "min_history_matches": args.min_history,
    })

    def log(msg):
        if not args.quiet:
            print(msg, flush=True)

    log("=== footbot backtest walk-forward ===")
    log(f"divisions={','.join(args.divisions)} saisons={','.join(args.seasons)}"
        f" evaluees={','.join(args.eval_seasons)} devig={','.join(args.devig)}")
    log(f"seuils: min_ev={args.min_ev:g} min_edge={args.min_edge:g}"
        f" max_edge={args.max_edge:g} max_prob={args.max_prob:g}"
        f" min_history={args.min_history}")
    eval_set = set(args.eval_seasons)
    dataset = load_dataset(args.seasons, args.divisions, args.csv_dir,
                           eval_seasons=eval_set, devigs=tuple(args.devig),
                           refresh=args.refresh, log=log)
    eval_matches = [rm for rm in dataset if rm.season in eval_set]
    log(f"dataset: {len(dataset)} matchs joues, {len(eval_matches)} a evaluer")
    if not eval_matches:
        print("aucun match d'evaluation: verifier --seasons/--eval-seasons", file=sys.stderr)
        return 1

    results: List[Tuple[dict, List[Bet]]] = []
    for xgw in args.xg_weights:
        for ew in args.elo_weights:
            for hl in args.half_lives:
                log(f"\n--- passe modele half_life={hl:g}j xg_weight={xgw:g}"
                    f" elo_weight={ew:g} ---")
                records = run_model_pass(dataset, eval_set, xgw, hl, cfg,
                                         elo_weight=ew, elo_k=args.elo_k,
                                         elo_hfa=args.elo_hfa,
                                         elo_min_games=args.elo_min_games)
                for dv in args.devig:
                    for w in args.anchor_weights:
                        for t in args.temps:
                            metrics = evaluate_1x2(records, w, dv, int(args.min_history),
                                                   temperature=t)
                            bets = run_select_pass(records, cfg, w, dv,
                                                   calibrate=args.calibrate,
                                                   calibrate_all=args.calibrate_all,
                                                   temperature=t)
                            res = {
                                "half_life_days": hl,
                                "xg_weight": xgw,
                                "elo_weight": ew,
                                "devig": dv,
                                "anchor_weight": w,
                                "temperature": t,
                                "calibrated": bool(args.calibrate or args.calibrate_all),
                                "calibrate_mode": ("all" if args.calibrate_all
                                                   else ("picks" if args.calibrate else None)),
                                "n_records": len(records),
                                "metrics": metrics,
                                "bets": summarize_bets(bets, args.ev_buckets),
                            }
                            results.append((res, bets))
                            log(_format_block(res))

    print(format_table([r for r, _ in results]))

    n_mature = max((r["metrics"]["n"] for r, _ in results), default=0)
    if args.out:
        payload = {
            "meta": {
                "divisions": args.divisions,
                "seasons": args.seasons,
                "eval_seasons": sorted(eval_set),
                "devigs": args.devig,
                "half_lives": args.half_lives,
                "xg_weights": args.xg_weights,
                "elo_weights": args.elo_weights,
                "elo_k": args.elo_k,
                "elo_hfa": args.elo_hfa,
                "elo_min_games": args.elo_min_games,
                "anchor_weights": args.anchor_weights,
                "temps": args.temps,
                "calibrated": bool(args.calibrate or args.calibrate_all),
                "calibrate_mode": ("all" if args.calibrate_all
                                   else ("picks" if args.calibrate else None)),
                "min_ev": args.min_ev,
                "min_edge": args.min_edge,
                "max_edge_plausible": args.max_edge,
                "max_prob_plausible": args.max_prob,
                "min_history_matches": args.min_history,
                "n_matches_total": len(dataset),
                "n_matches_eval": len(eval_matches),
                "n_matches_mature": n_mature,
                "limitations": [
                    "Elo interne modelise en walk-forward (meme regle que la prod, K "
                    "adaptatif, sans Elo externe ni croisement) ; absences, arbitre, "
                    "multi-sources, drift de cotes et agents ne sont pas modelises ; "
                    "calibration bayesienne simulee seulement avec --calibrate "
                    "(picks emis) ou --calibrate-all (toutes les predictions)",
                    "completeness fixee a 1.0 (seuils EV/edge/plausibilite/historique reels)",
                    "prix jouable = meilleure cote d'ouverture reelle (pseudo-books exclus) ; "
                    "cloture = reference CLV uniquement",
                    "pas de colonnes xG dans les CSV 2425/2526 : xg_weight n'agit qu'en 2627",
                ],
            },
            "configs": [r for r, _ in results],
        }
        _write_json(args.out, payload)
        log(f"synthese JSON -> {args.out}")
    if args.bets_out:
        payload = {"configs": [
            dict(r, bet_list=[asdict(b) for b in bets]) for r, bets in results]}
        _write_json(args.bets_out, payload)
        log(f"paris detailles JSON -> {args.bets_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
