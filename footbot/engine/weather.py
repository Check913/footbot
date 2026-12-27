# -*- coding: utf-8 -*-
"""Meteo au lieu du match : ajustement BORNE des attentes de buts.

La pluie forte, le vent fort et les temperatures extremes reduisent en general
le nombre de buts (jeu haché, moins de precision). On modelise cela par un
facteur multiplicatif <= 1 applique aux DEUX lambdas (domicile et exterieur),
plafonne (defaut -15 %) et jamais invente : sans prevision reelle a l'heure
du coup d'envoi, le facteur reste 1.0 et aucun signal n'est emis.

Fonctions :
- weather_factor(precip_mm, wind_kmh, temp_c, cfg) -> (factor, signals)
- assess_weather(data, cfg) -> dict (available, factor, level, signals, ...)
- weather_summary(wx) / weather_payload(wx)
"""
from typing import Dict, List, Optional, Tuple


def _num(cfg, key: str, default: float) -> float:
    try:
        v = cfg.get("weather." + key) if cfg is not None else None
    except Exception:
        v = None
    try:
        return float(v) if v is not None else float(default)
    except Exception:
        return float(default)


def _ramp(x: Optional[float], lo: float, hi: float) -> float:
    """0 sous lo, 1 au-dessus de hi, lineaire entre les deux."""
    if x is None or hi <= lo:
        return 0.0
    if x <= lo:
        return 0.0
    if x >= hi:
        return 1.0
    return (x - lo) / (hi - lo)


def weather_factor(precip_mm: Optional[float], wind_kmh: Optional[float],
                   temp_c: Optional[float], cfg=None) -> Tuple[float, List[Dict]]:
    """Facteur multiplicatif des lambdas (<= 1.0) + signaux lisibles.

    Regles (bornes, poids par defaut dans config.py section 'weather') :
    - pluie   : 0.5 mm/h -> debut, 4 mm/h -> -6 % (max)
    - vent    : 25 km/h  -> debut, 50 km/h -> -6 % (max)
    - froid   : -3 C     -> debut, -11 C  -> -3 % (max)
    - chaleur : 32 C     -> debut, 40 C   -> -3 % (max)
    Le total est plafonne a max_total_drop (-15 % par defaut).
    """
    signals: List[Dict] = []
    drop = 0.0

    # --- pluie ---
    r = _ramp(precip_mm, _num(cfg, "rain_soft_mm", 0.5),
              _num(cfg, "rain_heavy_mm", 4.0))
    if r > 0:
        w = _num(cfg, "w_rain_max", 0.06) * r
        drop += w
        etat = "forte" if r >= 0.75 else ("moderee" if r >= 0.35 else "faible")
        signals.append({"code": "pluie",
                        "detail": "Pluie %.1f mm/h (%s)"
                                  % (float(precip_mm), etat)})

    # --- vent ---
    r = _ramp(wind_kmh, _num(cfg, "wind_soft_kmh", 25.0),
              _num(cfg, "wind_strong_kmh", 50.0))
    if r > 0:
        w = _num(cfg, "w_wind_max", 0.06) * r
        drop += w
        etat = "fort" if r >= 0.75 else ("modere" if r >= 0.35 else "sensible")
        signals.append({"code": "vent",
                        "detail": "Vent %.0f km/h (%s)" % (float(wind_kmh), etat)})

    # --- temperature (froid OU chaleur) ---
    cold_c = _num(cfg, "cold_c", -3.0)
    heat_c = _num(cfg, "heat_c", 32.0)
    r_cold = _ramp(-(temp_c) if temp_c is not None else None, -cold_c, -cold_c + 8.0)
    r_heat = _ramp(temp_c, heat_c, heat_c + 8.0)
    r_t = max(r_cold, r_heat)
    if r_t > 0:
        w = _num(cfg, "w_temp_max", 0.03) * r_t
        drop += w
        if r_heat >= r_cold:
            signals.append({"code": "chaleur",
                            "detail": "Chaleur %.0f C" % float(temp_c)})
        else:
            signals.append({"code": "froid",
                            "detail": "Froid %.0f C" % float(temp_c)})

    cap = _num(cfg, "max_total_drop", 0.15)
    drop = max(0.0, min(cap, drop))
    factor = round(1.0 - drop, 4)
    return factor, signals


def _level(drop: float) -> str:
    if drop <= 0.005:
        return "clement"
    if drop <= 0.03:
        return "leger"
    if drop <= 0.08:
        return "marque"
    return "severe"


def assess_weather(data: Optional[Dict], cfg=None) -> Dict:
    """Transforme la lecture brute Open-Meteo en dict d'analyse (jamais d'exception)."""
    out: Dict = {
        "available": False, "city": None, "country": None,
        "kickoff_local": None, "precip_mm": None, "wind_kmh": None,
        "temp_c": None, "factor": 1.0, "level": "inconnu", "signals": [],
    }
    if not isinstance(data, dict):
        return out
    city = data.get("city")
    country = data.get("country")
    out["city"] = (str(city).strip() if city else None)
    out["country"] = (str(country).strip() if country else None)
    out["kickoff_local"] = data.get("hour") or data.get("kickoff_utc")

    def _f(key):
        v = data.get(key)
        if v is None:
            return None
        try:
            return float(v)
        except Exception:
            return None

    precip, wind, temp = _f("precip_mm"), _f("wind_kmh"), _f("temp_c")
    if precip is None and wind is None and temp is None:
        return out
    out["precip_mm"] = round(precip, 1) if precip is not None else None
    out["wind_kmh"] = round(wind, 1) if wind is not None else None
    out["temp_c"] = round(temp, 1) if temp is not None else None
    factor, signals = weather_factor(precip, wind, temp, cfg)
    out["available"] = True
    out["factor"] = factor
    out["signals"] = signals
    out["level"] = _level(1.0 - factor)
    return out


def weather_summary(wx: Optional[Dict]) -> str:
    """Resume lisible (logs, risques, raisons)."""
    if not wx or not wx.get("available"):
        return "meteo indisponible"
    bits = [s["detail"] for s in (wx.get("signals") or [])]
    city = wx.get("city") or "?"
    tail = (" -> buts x%.2f" % float(wx.get("factor") or 1.0)
            if float(wx.get("factor") or 1.0) < 1.0 else "")
    if not bits:
        temps = []
        if wx.get("temp_c") is not None:
            temps.append("%.0f C" % wx["temp_c"])
        if wx.get("wind_kmh") is not None:
            temps.append("vent %.0f km/h" % wx["wind_kmh"])
        bits = [", ".join(temps) or "conditions normales"]
    return "%s : %s%s" % (city, " ; ".join(bits), tail)


def weather_payload(wx: Optional[Dict]) -> Optional[Dict]:
    """Version JSON-serialisable (preuve Telegram / kv analysis)."""
    if not wx or not wx.get("available"):
        return None
    return {
        "city": wx.get("city"), "country": wx.get("country"),
        "hour": wx.get("kickoff_local"),
        "precip_mm": wx.get("precip_mm"), "wind_kmh": wx.get("wind_kmh"),
        "temp_c": wx.get("temp_c"), "factor": wx.get("factor"),
        "level": wx.get("level"),
        "signals": list(wx.get("signals") or []),
    }
