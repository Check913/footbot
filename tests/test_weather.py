# -*- coding: utf-8 -*-
"""Meteo au lieu du match : facteur borne sur les lambdas, geocodage
Open-Meteo (alias pays), source meteo a l'heure exacte du coup d'envoi,
et persistance de la ville du stade ESPN dans alt_ids."""
import json
import logging
import os
import sys
from datetime import date, datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.config import Config
from footbot.db import DB
from footbot.engine.weather import (assess_weather, weather_factor,
                                    weather_payload, weather_summary)
from footbot.models import Match
from footbot.sources.espn import EspnSource
from footbot.sources.weather import WeatherSource, pick_geocode


class _Res:
    def __init__(self, payload):
        self._p = payload

    def json(self):
        return self._p


class _RoutingFetch:
    """Renvoie le payload geo pour le geocodage et le payload forecast sinon."""

    def __init__(self, geo, forecast):
        self.geo = geo
        self.forecast = forecast
        self.urls = []

    def get(self, url, kind=None, respect_robots=True):
        self.urls.append(url)
        return _Res(self.geo if "geocoding-api" in url else self.forecast)


# ---------------- facteur borne ----------------
def test_weather_factor_neutral_when_mild():
    f, sig = weather_factor(0.0, 5.0, 12.0, Config("absent.json"))
    assert f == 1.0
    assert sig == []


def test_weather_factor_rain_heavy():
    f, sig = weather_factor(4.0, None, None, Config("absent.json"))
    assert abs(f - 0.94) < 1e-9
    assert sig and sig[0]["code"] == "pluie"
    assert "forte" in sig[0]["detail"]


def test_weather_factor_wind_strong():
    f, sig = weather_factor(None, 50.0, None, Config("absent.json"))
    assert abs(f - 0.94) < 1e-9
    assert any(s["code"] == "vent" for s in sig)


def test_weather_factor_temp_extremes():
    cold, sig_c = weather_factor(None, None, -11.0, Config("absent.json"))
    heat, sig_h = weather_factor(None, None, 40.0, Config("absent.json"))
    assert abs(cold - 0.97) < 1e-9
    assert abs(heat - 0.97) < 1e-9
    assert sig_c[0]["code"] == "froid" and sig_h[0]["code"] == "chaleur"


def test_weather_factor_total_capped():
    # pluie max 6% + vent max 6% + froid max 3% = 15% = plafond par defaut
    f, sig = weather_factor(10.0, 60.0, -20.0, Config("absent.json"))
    assert abs(f - 0.85) < 1e-9
    assert len(sig) == 3


def test_weather_factor_cap_custom(tmp_path):
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps({"weather": {"max_total_drop": 0.05}}), encoding="utf-8")
    f, _ = weather_factor(10.0, 60.0, -20.0, Config(str(p)))
    assert abs(f - 0.95) < 1e-9


# ---------------- assess / summary / payload ----------------
def test_assess_weather_unavailable():
    wx = assess_weather(None, Config("absent.json"))
    assert wx["available"] is False
    assert wx["factor"] == 1.0
    assert weather_payload(wx) is None


def test_assess_weather_available_rounds_and_factor():
    wx = assess_weather({"city": "Coventry", "country": "United Kingdom",
                         "hour": "2026-12-27T15:00",
                         "precip_mm": 3.24, "wind_kmh": 41.6, "temp_c": 2.0},
                        Config("absent.json"))
    assert wx["available"] is True
    assert wx["precip_mm"] == 3.2 and wx["wind_kmh"] == 41.6
    assert wx["factor"] < 1.0
    assert wx["level"] in ("leger", "marque", "severe")
    s = weather_summary(wx)
    assert "Coventry" in s and "Pluie" in s
    pl = weather_payload(wx)
    assert pl["city"] == "Coventry" and pl["factor"] == wx["factor"]


# ---------------- geocodage : alias pays + choix du plus peuple ----------------
def test_pick_geocode_country_alias_england_to_uk():
    results = [
        {"name": "Coventry", "country": "United Kingdom", "country_code": "GB",
         "latitude": 52.40656, "longitude": -1.51217, "population": 345385},
        {"name": "Coventry", "country": "United States", "country_code": "US",
         "latitude": 41.7001, "longitude": -71.68284, "population": 35500},
    ]
    best = pick_geocode(results, country="England", city="Coventry")
    assert best is not None and best["country"] == "United Kingdom"


def test_pick_geocode_country_alias_turkiye_with_accents():
    # ESPN publie "Türkiye", Open-Meteo "Republic of Türkiye" : les accents
    # sont retires AVANT l'alias -> les deux tombent sur "turkey".
    results = [{"name": "Istanbul", "country": "Republic of Türkiye",
                "country_code": "TR", "latitude": 41.01, "longitude": 28.96,
                "population": 15701602},
               {"name": "Istanbul", "country": "United States",
                "country_code": "US", "latitude": 40.0, "longitude": -80.0,
                "population": 500}]
    best = pick_geocode(results, country="Türkiye", city="Istanbul")
    assert best is not None and best["country"] == "Republic of Türkiye"
    # et l'inverse : Open-Meteo "Turkey" face a ESPN "Türkiye"
    results2 = [{"name": "Ankara", "country": "Turkey", "country_code": "TR",
                 "latitude": 39.93, "longitude": 32.86, "population": 5137000}]
    assert pick_geocode(results2, country="Türkiye", city="Ankara") is not None


def test_pick_geocode_unknown_country_returns_none():
    results = [{"name": "Coventry", "country": "United States",
                "country_code": "US", "latitude": 41.7, "longitude": -71.6,
                "population": 35500}]
    assert pick_geocode(results, country="England") is None


def test_pick_geocode_without_country_picks_most_populous():
    results = [
        {"name": "Coventry", "country": "United States", "latitude": 41.7,
         "longitude": -71.6, "population": 35500},
        {"name": "Coventry", "country": "United Kingdom", "latitude": 52.4,
         "longitude": -1.5, "population": 345385},
    ]
    best = pick_geocode(results, country="", city="Coventry")
    assert best is not None and best["country"] == "United Kingdom"


# ---------------- source meteo a l'heure exacte du KO ----------------
GEO = {"results": [
    {"name": "Coventry", "country": "United Kingdom", "country_code": "GB",
     "latitude": 52.40656, "longitude": -1.51217, "population": 345385},
    {"name": "Coventry", "country": "United States", "country_code": "US",
     "latitude": 41.7001, "longitude": -71.68284, "population": 35500},
]}
TIMES = ["2026-12-27T%02d:00" % h for h in range(24)]
PRECIP = [0.0] * 24
WIND = [10.0] * 24
TEMP = [8.0] * 24
PRECIP[15], WIND[15], TEMP[15] = 3.2, 42.0, 2.0
FORECAST = {"hourly": {"time": TIMES, "precipitation": PRECIP,
                       "wind_speed_10m": WIND, "temperature_2m": TEMP}}


def _wx_match(**alt):
    a = {"espn_venue_city": "Coventry", "espn_venue_country": "England"}
    a.update(alt)
    return Match(match_id="espn:1", source="espn",
                 kickoff_utc=datetime(2026, 12, 27, 15, 0, tzinfo=timezone.utc),
                 home="Coventry City", away="Stoke City", league="eng.2",
                 alt_ids=a)


def test_weather_source_picks_kickoff_hour(tmp_path):
    db = DB(str(tmp_path / "w.sqlite3"))
    fetch = _RoutingFetch(GEO, FORECAST)
    src = WeatherSource(Config("absent.json"), fetch, db, logging.getLogger("t"))
    data = src.fetch_weather(_wx_match())
    assert data is not None
    assert data["precip_mm"] == 3.2 and data["wind_kmh"] == 42.0
    assert data["temp_c"] == 2.0 and data["city"] == "Coventry"
    assert data["hour"] == "2026-12-27T15:00"
    assert "geocoding-api.open-meteo.com" in fetch.urls[0]
    assert "api.open-meteo.com/v1/forecast" in fetch.urls[1]
    assert "start_date=2026-12-27" in fetch.urls[1]
    assert "end_date=2026-12-27" in fetch.urls[1]


def test_weather_source_geocode_cached_in_kv(tmp_path):
    db = DB(str(tmp_path / "w.sqlite3"))
    fetch = _RoutingFetch(GEO, FORECAST)
    src = WeatherSource(Config("absent.json"), fetch, db, logging.getLogger("t"))
    assert src.fetch_weather(_wx_match()) is not None
    assert src.fetch_weather(_wx_match()) is not None
    # le geocodage n'est appele qu'une seule fois (cache kv 30 jours)
    assert sum("geocoding-api" in u for u in fetch.urls) == 1


def test_weather_source_without_city_no_network(tmp_path):
    db = DB(str(tmp_path / "w.sqlite3"))
    fetch = _RoutingFetch(GEO, FORECAST)
    src = WeatherSource(Config("absent.json"), fetch, db, logging.getLogger("t"))
    assert src.fetch_weather(_wx_match(espn_venue_city="")) is None
    assert fetch.urls == []


def test_weather_source_missing_hour_returns_none(tmp_path):
    db = DB(str(tmp_path / "w.sqlite3"))
    fc = {"hourly": {"time": ["2026-12-27T09:00"],
                     "precipitation": [1.0], "wind_speed_10m": [5.0],
                     "temperature_2m": [7.0]}}
    src = WeatherSource(Config("absent.json"), _RoutingFetch(GEO, fc), db,
                        logging.getLogger("t"))
    assert src.fetch_weather(_wx_match()) is None


# ---------------- ESPN : ville du stade persistee dans alt_ids ----------------
ESPN_PAYLOAD = {
    "events": [{
        "id": "401900001",
        "date": "2026-12-27T15:00:00Z",
        "status": {"type": {"state": "pre"}},
        "competitions": [{
            "venue": {"fullName": "Coventry Building Society Arena",
                      "address": {"city": "Coventry", "country": "England"}},
            "competitors": [
                {"homeAway": "home",
                 "team": {"id": "1", "displayName": "Coventry City"}},
                {"homeAway": "away",
                 "team": {"id": "2", "displayName": "Stoke City"}},
            ],
        }],
    }],
}


class _FetchStub:
    def __init__(self, payload):
        self.payload = payload

    def get(self, url, kind=None, respect_robots=True):
        return _Res(self.payload)


def test_espn_venue_city_persisted_in_alt_ids(tmp_path):
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps({"sources": {"espn": {"slugs": ["eng.2"]}}}),
                 encoding="utf-8")
    src = EspnSource(Config(str(p)), _FetchStub(ESPN_PAYLOAD), db=None,
                     log=logging.getLogger("t"))
    got = src.fetch_day_matches(date(2026, 12, 27))
    assert len(got) == 1
    m = got[0]
    assert m.alt_ids.get("espn_venue_city") == "Coventry"
    assert m.alt_ids.get("espn_venue_country") == "England"


# ---------------- backtest meteo : summarize / hour_key (synthetique) ----------------
def test_weather_backtest_summarize_synthetic():
    from tools.weather_backtest import summarize, hour_key
    rows = [
        {"factor": 1.0, "total": 2, "level": "clement",
         "precip_mm": 0.0, "wind_kmh": 10.0, "temp_c": 10.0},
        {"factor": 1.0, "total": 4, "level": "clement",
         "precip_mm": 0.0, "wind_kmh": 10.0, "temp_c": 10.0},
        {"factor": 0.94, "total": 1, "level": "marque",
         "precip_mm": 4.0, "wind_kmh": 10.0, "temp_c": 10.0},
        {"factor": 0.97, "total": 2, "level": "leger",
         "precip_mm": 0.0, "wind_kmh": 30.0, "temp_c": 10.0},
    ]
    out = summarize(rows, n_boot=100)
    assert out["overall"]["n"] == 4
    assert out["neutral"]["n"] == 2 and out["adjusted"]["n"] == 2
    assert out["neutral"]["mean_total"] == 3.0
    assert out["adjusted"]["mean_total"] == 1.5
    assert out["share_adjusted"] == 0.5
    assert out["subgroups"]["precip>=4"]["n"] == 1
    assert out["subgroups"]["wind>=30"]["n"] == 1
    assert out["subgroups"]["wind>=50"] is None
    assert hour_key(datetime(2026, 12, 27, 15, 30, tzinfo=timezone.utc)) == "2026-12-27T15:00"


def test_weather_adjust_disabled_by_default():
    # backtest historique non concluant (tools/weather_backtest.py) : la meteo reste
    # une information, mais n'ajuste plus les lambdas par defaut.
    assert Config("absent.json").get("analysis.weather_adjust") is False
