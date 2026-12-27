#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backtest de l'heuristique meteo (footbot.engine.weather) sur l'historique.

But : savoir si le facteur pluie/vent/froid utilise en production (facteur <= 1
applique aux lambdas, plafond -15 %) est soutenu par les resultats reels, ou
s'il s'agit d'un placebo. Aucun reglage n'est fait ici : on mesure.

Methode :
  1. Equipes -> ville du stade : API core ESPN
     (leagues/{slug}/seasons/{year}/teams -> chaque equipe -> venue.address.city),
     cache disque par (slug, saison).
  2. Ville -> lat/lon : geocodage Open-Meteo (pick_geocode de la source meteo
     de production, alias pays compris), cache disque.
  3. Meteo HISTORIQUE horaire (archive-api.open-meteo.com) par ville sur la
     plage des saisons : precipitation, wind_speed_10m, temperature_2m, UTC.
  4. Chaque match joue (CSV football-data via tools/backtest.py::load_dataset)
     est apparie a l'heure EXACTE de son coup d'envoi ; le facteur est calcule
     par assess_weather (le code de production, poids par defaut).
  5. Comparaison des buts totaux / Over 2.5 entre matchs 'ajustes' (facteur < 1)
     et 'neutres' (facteur == 1), IC bootstrap ; correlations precip/vent/temp.

Limites : la ville du stade vient de la saison ESPN courante pour les equipes
presentes dans seasons/{year}/teams ; les equipes non appariees sont comptees
et exclues (aucune donnee inventee). Les heures de coup d'envoi des CSV
football-data sont en heure de Londres (kickoff_utc de production).

Usage :
  python tools/weather_backtest.py                       # 2425,2526 ; 11 divisions
  python tools/weather_backtest.py --divisions E0,SP1 --seasons 2526
  python tools/weather_backtest.py --refresh            # force le reseau
"""
import argparse
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from footbot.engine.weather import assess_weather
from footbot.normalize import norm_team, similar
from footbot.sources.weather import pick_geocode
from tools.backtest import load_dataset, make_cfg

CORE = "https://sports.core.api.espn.com/v2/sports/soccer"
GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
UA = "footbot-weather-backtest/1.0 (research; no commercial use)"

# divisions football-data -> slug ESPN
DIV_TO_SLUG = {
    "E0": "eng.1", "E1": "eng.2", "SP1": "esp.1", "D1": "ger.1",
    "I1": "ita.1", "F1": "fra.1", "N1": "ned.1", "P1": "por.1",
    "B1": "bel.1", "T1": "tur.1", "G1": "gre.1",
}
DEFAULT_DIVISIONS = "E0,E1,SP1,D1,I1,F1,B1,N1,P1,T1,G1"
DEFAULT_SEASONS = "2425,2526"


# ---------------------------------------------------------------------------
# IO
# ---------------------------------------------------------------------------
def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def _get_json(url, timeout=90, retries=3, pause=1.4):
    """GET JSON avec retries ; retourne None en cas d'echec (jamais d'exception)."""
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:                       # noqa: BLE001
            last = e
            time.sleep(pause * (attempt + 1))
    print(f"  ! GET echoue {url[:110]} : {last}")
    return None


# ---------------------------------------------------------------------------
# 1. equipes ESPN -> ville du stade
# ---------------------------------------------------------------------------
def season_year(season_code: str) -> int:
    """'2425' -> 2024 (annee de debut de saison, parametre ESPN)."""
    return 2000 + int(str(season_code)[:2])


def fetch_season_teams(slug: str, year: int, cache_dir: str,
                       refresh: bool = False, workers: int = 6) -> list:
    """[{displayName, shortDisplayName, city, country, venue}] pour un (slug, annee)."""
    path = os.path.join(cache_dir, f"teams_{slug}_{year}.json")
    if not refresh:
        cached = _read_json(path)
        if isinstance(cached, list):
            return cached
    d = _get_json(f"{CORE}/leagues/{slug}/seasons/{year}/teams?limit=100")
    if not d:
        return []
    refs = [it.get("$ref") for it in (d.get("items") or []) if it.get("$ref")]

    def one(ref):
        o = _get_json(ref)
        if not isinstance(o, dict):
            return None
        v = o.get("venue") or {}
        a = v.get("address") or {}
        return {"displayName": o.get("displayName"),
                "shortDisplayName": o.get("shortDisplayName"),
                "city": a.get("city"), "country": a.get("country"),
                "venue": v.get("fullName")}

    with ThreadPoolExecutor(max_workers=workers) as ex:
        rows = [r for r in ex.map(one, refs) if r]
    _write_json(path, rows)
    return rows


def build_team_index(divisions, seasons, cache_dir, refresh=False, log=print):
    """{div: [{norm, short_norm, city, country, displayName}]} (dedoublonne)."""
    idx = {}
    for div in divisions:
        slug = DIV_TO_SLUG.get(div)
        if not slug:
            continue
        seen = {}
        for season in seasons:
            rows = fetch_season_teams(slug, season_year(season), cache_dir, refresh=refresh)
            for t in rows or []:
                name = (t.get("displayName") or "").strip()
                if not name:
                    continue
                n = norm_team(name)
                if n not in seen:
                    seen[n] = {"norm": n,
                               "short_norm": norm_team(t.get("shortDisplayName") or ""),
                               "city": (t.get("city") or "").strip() or None,
                               "country": (t.get("country") or "").strip() or None,
                               "displayName": name}
        idx[div] = list(seen.values())
        log(f"  equipes {div}: {len(idx[div])} (saisons {','.join(seasons)})")
    return idx


def resolve_city(teams, home_norm: str):
    """Trouve l'equipe dont le nom normalise (ou court) correspond au home_norm."""
    if not teams or not home_norm:
        return None
    for t in teams:
        if t["norm"] == home_norm or (t["short_norm"] and t["short_norm"] == home_norm):
            if t.get("city"):
                return t
    best, score = None, 0.0
    for t in teams:
        s = max(similar(t["norm"], home_norm),
                similar(t["short_norm"], home_norm) if t.get("short_norm") else 0.0)
        if s > score:
            best, score = t, s
    if best is not None and score >= 0.80 and best.get("city"):
        return best
    return None


# ---------------------------------------------------------------------------
# 2. geocodage (cache disque partage)
# ---------------------------------------------------------------------------
class GeoCache:
    def __init__(self, cache_dir, refresh=False):
        self.path = os.path.join(cache_dir, "geo.json")
        self.refresh = refresh
        self.data = _read_json(self.path) or {}

    def lookup(self, city: str, country: str):
        key = f"{(city or '').strip().lower()}|{(country or '').strip().lower()}"
        if not self.refresh and key in self.data:
            return self.data[key]
        q = urllib.parse.urlencode({"name": city, "count": 10,
                                    "language": "en", "format": "json"})
        d = _get_json(f"{GEO_URL}?{q}")
        best = pick_geocode((d or {}).get("results") or [], country=country or "",
                            city=city)
        out = None
        if best and best.get("latitude") is not None:
            out = {"lat": float(best["latitude"]), "lon": float(best["longitude"]),
                   "name": best.get("name"), "country": best.get("country")}
        self.data[key] = out
        _write_json(self.path, self.data)
        time.sleep(0.2)
        return out


# ---------------------------------------------------------------------------
# 3. archive meteo horaire par ville
# ---------------------------------------------------------------------------
def archive_path(cache_dir, lat, lon, start, end):
    return os.path.join(cache_dir, f"archive_{lat:.4f}_{lon:.4f}_{start}_{end}.json")


def fetch_archive(lat, lon, start, end, cache_dir, refresh=False, timeout=180):
    """{time[], precipitation[], wind_speed_10m[], temperature_2m[]} (UTC)."""
    path = archive_path(cache_dir, lat, lon, start, end)
    if not refresh:
        cached = _read_json(path)
        if isinstance(cached, dict) and cached.get("time"):
            return cached
    q = urllib.parse.urlencode({
        "latitude": round(float(lat), 4), "longitude": round(float(lon), 4),
        "start_date": start, "end_date": end,
        "hourly": "precipitation,wind_speed_10m,temperature_2m",
        "timezone": "UTC"})
    d = _get_json(f"{ARCHIVE_URL}?{q}", timeout=timeout)
    if not isinstance(d, dict):
        return None
    h = d.get("hourly") or {}
    out = {"lat": lat, "lon": lon, "time": h.get("time") or [],
           "precipitation": h.get("precipitation") or [],
           "wind_speed_10m": h.get("wind_speed_10m") or [],
           "temperature_2m": h.get("temperature_2m") or []}
    if not out["time"]:
        return None
    _write_json(path, out)
    return out


def index_from_archive(arch):
    """{'YYYY-MM-DDTHH:00': (precip_mm, wind_kmh, temp_c)}."""
    if not isinstance(arch, dict):
        return {}
    times = arch.get("time") or []
    p = arch.get("precipitation") or []
    w = arch.get("wind_speed_10m") or []
    t = arch.get("temperature_2m") or []
    n = min(len(times), len(p), len(w), len(t))
    return {str(times[i])[:16]: (p[i], w[i], t[i]) for i in range(n)}


def hour_key(dt) -> str:
    """Heure UTC du coup d'envoi au format de l'archive ('YYYY-MM-DDTHH:00')."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:00")


def match_weather(kickoff_utc, index):
    if kickoff_utc is None or not index:
        return None
    return index.get(hour_key(kickoff_utc))


# ---------------------------------------------------------------------------
# 5. stats
# ---------------------------------------------------------------------------
def _mean(xs):
    return (sum(xs) / len(xs)) if xs else None


def _group_stat(group):
    if not group:
        return None
    totals = [r["total"] for r in group]
    return {"n": len(totals),
            "mean_total": round(_mean(totals), 4),
            "over25": round(sum(1 for x in totals if x >= 3) / len(totals), 4)}


def _boot_diff(a, b, n_boot=2000, seed=7):
    """(a - b) ; IC 95 % bootstrap. None si un groupe est vide."""
    if not a or not b:
        return None
    try:
        import numpy as np
    except Exception:
        return None
    rng = np.random.default_rng(seed)
    aa = np.asarray(a, dtype=float)
    bb = np.asarray(b, dtype=float)
    point = float(aa.mean() - bb.mean())
    diffs = np.empty(n_boot)
    for i in range(n_boot):
        diffs[i] = (rng.choice(aa, size=len(aa), replace=True).mean()
                    - rng.choice(bb, size=len(bb), replace=True).mean())
    return {"point": round(point, 4),
            "ci95": [round(float(np.percentile(diffs, 2.5)), 4),
                     round(float(np.percentile(diffs, 97.5)), 4)]}


def _pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = math.sqrt(sum((v - mx) ** 2 for v in xs))
    sy = math.sqrt(sum((v - my) ** 2 for v in ys))
    if sx <= 0 or sy <= 0:
        return None
    r = sum((xs[i] - mx) * (ys[i] - my) for i in range(n)) / (sx * sy)
    t = r * math.sqrt((n - 2) / max(1e-12, 1 - r * r))
    return {"r": round(r, 4), "t": round(t, 2), "n": n}


def _subgroup(rows, pred, seed=7, n_boot=2000):
    """Sous-groupe (condition meteo) vs reste : n, buts/match, over25, diff + IC."""
    grp = [r for r in rows if pred(r)]
    rest = [r for r in rows if not pred(r)]
    st = _group_stat(grp)
    if st is None:
        return None
    out = {"n": st["n"], "mean_total": st["mean_total"], "over25": st["over25"]}
    d = _boot_diff([r["total"] for r in grp], [r["total"] for r in rest],
                   n_boot, seed)
    if d:
        out["diff_vs_rest"] = d
    return out


def _subgroups(rows):
    """Effet des conditions les plus dures (le facteur lineaire y est actif)."""
    def _p(r):
        return float(r.get("precip_mm") or 0.0)

    def _w(r):
        return float(r.get("wind_kmh") or 0.0)

    def _t(r):
        return r.get("temp_c")

    tests = {
        "precip>=1": lambda r: _p(r) >= 1.0,
        "precip>=2": lambda r: _p(r) >= 2.0,
        "precip>=4": lambda r: _p(r) >= 4.0,
        "wind>=30": lambda r: _w(r) >= 30.0,
        "wind>=40": lambda r: _w(r) >= 40.0,
        "wind>=50": lambda r: _w(r) >= 50.0,
        "temp<=0": lambda r: _t(r) is not None and float(_t(r)) <= 0.0,
        "temp<=-3": lambda r: _t(r) is not None and float(_t(r)) <= -3.0,
        "temp>=30": lambda r: _t(r) is not None and float(_t(r)) >= 30.0,
    }
    return {name: _subgroup(rows, pred) for name, pred in tests.items()}


def summarize(rows, seed=7, n_boot=2000):
    """Comparaison des buts totaux : ajustes (facteur < 1) vs neutres."""
    neut = [r for r in rows if float(r["factor"]) >= 0.9999]
    adj = [r for r in rows if float(r["factor"]) < 0.9999]
    out = {
        "overall": _group_stat(rows),
        "neutral": _group_stat(neut),
        "adjusted": _group_stat(adj),
        "share_adjusted": round(len(adj) / len(rows), 4) if rows else 0.0,
        "diff_total_adjusted_minus_neutral": _boot_diff(
            [r["total"] for r in adj], [r["total"] for r in neut], n_boot, seed),
        "diff_over25_adjusted_minus_neutral": _boot_diff(
            [1.0 if r["total"] >= 3 else 0.0 for r in adj],
            [1.0 if r["total"] >= 3 else 0.0 for r in neut], n_boot, seed),
        "by_level": {},
        "correlations": {},
        "implied_mean_factor": (round(_mean([float(r["factor"]) for r in rows]), 4)
                                if rows else None),
    }
    levels = {}
    for r in rows:
        levels.setdefault(str(r.get("level") or "?"), []).append(r)
    for lv in ("clement", "leger", "marque", "severe"):
        if lv in levels:
            out["by_level"][lv] = _group_stat(levels[lv])
    out["correlations"] = {
        "precip_vs_total": _pearson([float(r["precip_mm"]) for r in rows],
                                    [float(r["total"]) for r in rows]),
        "wind_vs_total": _pearson([float(r["wind_kmh"]) for r in rows],
                                  [float(r["total"]) for r in rows]),
        "temp_vs_total": _pearson([float(r["temp_c"]) for r in rows],
                                  [float(r["total"]) for r in rows]),
    }
    out["subgroups"] = _subgroups(rows)
    return out


# ---------------------------------------------------------------------------
# orchestration
# ---------------------------------------------------------------------------
def run(seasons, divisions, out_path, cache_dir, csv_cache_dir,
        refresh=False, workers=4, start=None, end=None, log=print):
    os.makedirs(cache_dir, exist_ok=True)
    log("1) Equipes ESPN (ville du stade)...")
    team_idx = build_team_index(divisions, seasons, cache_dir, refresh=refresh, log=log)

    log("2) Jeu de donnees football-data...")
    rows_all = load_dataset(seasons, divisions, csv_cache_dir, eval_seasons=[],
                            devigs=(), refresh=False, log=log)

    cfg = make_cfg()
    geo = GeoCache(cache_dir, refresh=refresh)

    rows, no_city, no_geo = [], 0, 0
    planned = []   # (rm, city, country, geo) -> attend l'archive
    for rm in rows_all:
        if rm.match.kickoff_utc is None:
            no_city += 1
            continue
        t = resolve_city(team_idx.get(rm.div) or [], rm.home_norm)
        if not t or not t.get("city"):
            no_city += 1
            continue
        g = geo.lookup(t["city"], t.get("country") or "")
        if not g:
            no_geo += 1
            continue
        planned.append((rm, t["city"], g))

    log(f"   matchs: {len(rows_all)} | ville resolue: {len(planned)} | "
        f"sans ville: {no_city} | geocodage KO: {no_geo}")

    # archives par ville unique (lat, lon)
    cities = {}
    for rm, city, g in planned:
        k = (round(g["lat"], 4), round(g["lon"], 4))
        cities.setdefault(k, city)
    # plage par defaut : debut de la plus ancienne saison -> fin de la plus recente
    if start is None:
        s0 = min(seasons)
        start = f"20{s0[:2]}-08-01"
    if end is None:
        s1 = max(seasons)
        end = f"20{s1[2:]}-06-30"
        # 2526 -> 2026-06-30 ; 2425 -> 2025-06-30
    log(f"3) Archive Open-Meteo : {len(cities)} villes, {start} -> {end} "
        f"(workers={workers})...")

    def _dl(item):
        (lat, lon), city = item
        time.sleep(0.25)
        return (lat, lon), fetch_archive(lat, lon, start, end, cache_dir,
                                         refresh=refresh)

    indexes = {}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for (latlon, arch) in ex.map(_dl, list(cities.items())):
            if arch:
                indexes[latlon] = index_from_archive(arch)
    log(f"   archives OK : {len(indexes)} / {len(cities)}")

    no_weather = 0
    for rm, city, g in planned:
        k = (round(g["lat"], 4), round(g["lon"], 4))
        idx = indexes.get(k)
        w = match_weather(rm.match.kickoff_utc, idx)
        if w is None:
            no_weather += 1
            continue
        p, wd, tc = w
        wx = assess_weather({"city": city, "precip_mm": p, "wind_kmh": wd,
                             "temp_c": tc, "hour": hour_key(rm.match.kickoff_utc)},
                            cfg)
        rows.append({
            "div": rm.div, "season": rm.season, "date": rm.day.isoformat(),
            "home": rm.home, "away": rm.away, "total": rm.hg + rm.ag,
            "factor": wx["factor"], "level": wx["level"],
            "precip_mm": wx["precip_mm"], "wind_kmh": wx["wind_kmh"],
            "temp_c": wx["temp_c"], "city": city,
        })

    res = {
        "params": {"seasons": seasons, "divisions": divisions,
                   "start": start, "end": end,
                   "weather_weights": "footbot.config.DEFAULTS['weather']"},
        "dataset": {"matches": len(rows_all), "matched_city": len(planned),
                    "no_city": no_city, "no_geocode": no_geo,
                    "no_weather": no_weather, "analyzed": len(rows)},
        **summarize(rows),
    }
    _write_json(out_path, res)

    log("")
    log("=== Resultat ===")
    d = res["dataset"]
    log(f"matchs analyses : {d['analyzed']} (sans ville {d['no_city']}, "
        f"sans meteo {d['no_weather']})")
    log(f"facteur < 1 : {res['adjusted']['n'] if res['adjusted'] else 0} "
        f"({res['share_adjusted'] * 100:.1f} %) | facteur moyen "
        f"{res['implied_mean_factor']}")
    if res["neutral"] and res["adjusted"]:
        log(f"buts/match neutres {res['neutral']['mean_total']:.3f} | "
            f"ajustes {res['adjusted']['mean_total']:.3f} | "
            f"diff {res['diff_total_adjusted_minus_neutral']}")
        log(f"over 2.5 neutres {res['neutral']['over25']:.3f} | "
            f"ajustes {res['adjusted']['over25']:.3f} | "
            f"diff {res['diff_over25_adjusted_minus_neutral']}")
    for lv, st in res["by_level"].items():
        log(f"  {lv}: n={st['n']} buts/match={st['mean_total']} over25={st['over25']}")
    log("sous-groupes (condition vs reste) :")
    for name, st in (res.get("subgroups") or {}).items():
        if not st:
            continue
        diff = st.get("diff_vs_rest") or {}
        log(f"  {name}: n={st['n']} buts/match={st['mean_total']} "
            f"diff={diff.get('point')} IC95={diff.get('ci95')}")
    log(f"correlations: {res['correlations']}")
    log(f"ecrit: {out_path}")
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description="Backtest meteo (Open-Meteo archive)")
    ap.add_argument("--seasons", default=DEFAULT_SEASONS)
    ap.add_argument("--divisions", default=DEFAULT_DIVISIONS)
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "weather_backtest.json"))
    ap.add_argument("--cache-dir", default=os.path.join(ROOT, "data", "weather_cache"))
    ap.add_argument("--csv-cache", default=os.path.join(ROOT, "data", "backtest_cache"))
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--start", default=None)
    ap.add_argument("--end", default=None)
    a = ap.parse_args(argv)
    seasons = [s.strip() for s in a.seasons.split(",") if s.strip()]
    divisions = [s.strip() for s in a.divisions.split(",") if s.strip()]
    run(seasons, divisions, a.out, a.cache_dir, a.csv_cache,
        refresh=a.refresh, workers=a.workers, start=a.start, end=a.end)
    return 0


if __name__ == "__main__":
    sys.exit(main())
