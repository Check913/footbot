# -*- coding: utf-8 -*-
"""Source meteo Open-Meteo (API JSON publique, sans cle) : pluie / vent /
temperature a l'heure du coup d'envoi, au lieu du stade du match.

- Geocodage de la ville du stade (persistee par ESPN dans
  ``alt_ids['espn_venue_city']`` / ``['espn_venue_country']``) via
  https://geocoding-api.open-meteo.com/v1/search ; le resultat est mis en cache
  en kv (``weather_geo:<city>|<country>``) pendant 30 jours.
- Prevision horaire via https://api.open-meteo.com/v1/forecast
  (hourly=precipitation,wind_speed_10m,temperature_2m, timezone=UTC) ; on lit
  la ligne dont l'heure correspond EXACTEMENT au coup d'envoi.

Comme les autres API JSON du projet (ESPN, Pinnacle, ClubElo...), l'appel passe
``respect_robots=False`` : Open-Meteo est une API de donnees destinee aux
programmes (son robots.txt ``Disallow: /`` vise les crawlers de contenu).

Aucune donnee inventee : sans ville, sans prevision a l'heure exacte du match
ou en cas d'erreur reseau -> None (le pipeline continue sans meteo).
"""
import json
from datetime import datetime, timezone
from typing import Dict, List, Optional
from urllib.parse import quote, urlencode

from ..models import utcnow
from .base import SourceAdapter

GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEO_TTL_S = 30 * 24 * 3600

# alias pays : ESPN publie "England"/"Scotland"... quand Open-Meteo renvoie
# "United Kingdom" ; on aligne les deux nomenclatures.
_COUNTRY_ALIASES = {
    "england": "united kingdom", "scotland": "united kingdom",
    "wales": "united kingdom", "northern ireland": "united kingdom",
    "usa": "united states", "united states of america": "united states",
    "republic of ireland": "ireland", "holland": "netherlands",
    "the netherlands": "netherlands", "czech republic": "czechia",
    "south korea": "south korea", "republic of korea": "south korea",
    "ivory coast": "cote d'ivoire", "turkiye": "turkey",
    "russia": "russia", "switzerland": "switzerland",
    "bosnia and herzegovina": "bosnia and herzegovina",
    "republic of turkiye": "turkey", "republic of turkey": "turkey",
    "republic of moldova": "moldova", "republic of ireland": "ireland",
}


def _strip_accents(s: str) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", s)
                   if not unicodedata.combining(c))


def _norm_country(s: str) -> str:
    # les accents sont retires avant l'alias : ESPN publie "Türkiye" et
    # Open-Meteo "Republic of Türkiye" -> les deux deviennent "turkey".
    s = _strip_accents((s or "").strip().lower())
    return _COUNTRY_ALIASES.get(s, s)


def pick_geocode(results: Optional[List[Dict]], country: str = "",
                 city: str = "") -> Optional[Dict]:
    """Choisit le resultat de geocodage le plus plausible.

    - si un pays est fourni : seuls les resultats de ce pays (alias compris)
      sont retenus, le plus peuple gagne ; aucun match -> None ;
    - sans pays : le plus peuple (les homonymes de petits villages sont ecartes).
    """
    if not results:
        return None
    want = _norm_country(country)
    want_city = (city or "").strip().lower()
    best, best_pop = None, -1.0
    for r in results:
        if not isinstance(r, dict):
            continue
        if r.get("latitude") is None or r.get("longitude") is None:
            continue
        if want:
            rc = _norm_country(r.get("country") or "")
            cc = _norm_country(r.get("country_code") or "")
            if rc != want and cc != want:
                continue
        pop = r.get("population") or 0
        try:
            pop = float(pop)
        except Exception:
            pop = 0.0
        # bonus si le nom correspond exactement (ex. "London" vs "London, Ontario")
        if want_city and (r.get("name") or "").strip().lower() == want_city:
            pop += 1e9
        if pop > best_pop:
            best, best_pop = r, pop
    return best


class WeatherSource(SourceAdapter):
    name = "weather"
    priority = 60

    # ---------- geocodage (cache kv 30 jours) ----------
    def _geocode(self, city: str, country: str) -> Optional[Dict]:
        key = "weather_geo:%s|%s" % (city.strip().lower(), _norm_country(country))
        cached = self.db.kv_get(key) if self.db is not None else None
        if isinstance(cached, dict) and cached.get("lat") is not None:
            try:
                ts = datetime.fromisoformat(str(cached.get("ts") or ""))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                if (utcnow() - ts).total_seconds() < GEO_TTL_S:
                    return cached
            except Exception:
                pass
        q = urlencode({"name": city, "count": 5, "language": "en", "format": "json"})
        res = self.fetch.get(f"{GEO_URL}?{q}", kind="meteo_geo",
                             respect_robots=False)
        if res is None:
            self._fail("geocode " + city)
            return None
        try:
            data = res.json()
        except Exception as e:
            self._fail(repr(e))
            return None
        chosen = pick_geocode((data or {}).get("results"), country=country, city=city)
        if not chosen:
            return None
        out = {
            "city": chosen.get("name") or city,
            "country": chosen.get("country") or country,
            "country_code": chosen.get("country_code"),
            "lat": chosen.get("latitude"), "lon": chosen.get("longitude"),
            "ts": utcnow().isoformat(),
        }
        try:
            if self.db is not None:
                self.db.kv_set(key, out)
        except Exception:
            pass
        return out

    # ---------- prevision a l'heure du coup d'envoi ----------
    def fetch_weather(self, match) -> Optional[dict]:
        alt = match.alt_ids or {}
        city = str(alt.get("espn_venue_city") or "").strip()
        country = str(alt.get("espn_venue_country") or "").strip()
        ko = match.kickoff_utc
        if not city or ko is None:
            return None
        if ko.tzinfo is None:
            ko = ko.replace(tzinfo=timezone.utc)
        ko = ko.astimezone(timezone.utc)
        geo = self._geocode(city, country)
        if not geo:
            return None
        day = ko.date().isoformat()
        hour_key = ko.strftime("%Y-%m-%dT%H:00")
        q = urlencode({
            "latitude": "%.4f" % float(geo["lat"]),
            "longitude": "%.4f" % float(geo["lon"]),
            "hourly": "precipitation,wind_speed_10m,temperature_2m",
            "start_date": day, "end_date": day, "timezone": "UTC",
        })
        res = self.fetch.get(f"{FORECAST_URL}?{q}", kind="meteo_forecast",
                             respect_robots=False)
        if res is None:
            self._fail("forecast " + city)
            return None
        try:
            data = res.json()
        except Exception as e:
            self._fail(repr(e))
            return None
        hourly = (data or {}).get("hourly") or {}
        times = hourly.get("time") or []
        try:
            idx = times.index(hour_key)
        except ValueError:
            # pas de prevision a l'heure exacte du coup d'envoi -> rien
            return None

        def _at(name):
            arr = hourly.get(name)
            if not isinstance(arr, list) or idx >= len(arr):
                return None
            v = arr[idx]
            try:
                return float(v) if v is not None else None
            except Exception:
                return None

        precip, wind, temp = _at("precipitation"), _at("wind_speed_10m"), _at("temperature_2m")
        if precip is None and wind is None and temp is None:
            return None
        self._ok()
        return {
            "city": geo.get("city") or city,
            "country": geo.get("country") or country,
            "lat": geo.get("lat"), "lon": geo.get("lon"),
            "kickoff_utc": ko.isoformat(), "hour": hour_key,
            "precip_mm": precip, "wind_kmh": wind, "temp_c": temp,
            "source": "open-meteo",
        }
