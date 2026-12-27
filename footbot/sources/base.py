# -*- coding: utf-8 -*-
"""Contrat des adapteurs de sources + routeur avec fallback et coupe-circuit."""
import logging
from datetime import date
from typing import Dict, List, Optional

from ..crossref import union_absences


class SourceAdapter:
    """Un adapteur implemente ce qu'il sait faire ; le routeur chaine les sources."""
    name = "base"
    priority = 50          # plus petit = plus prioritaire

    def __init__(self, cfg, fetcher, db, log: logging.Logger):
        self.cfg = cfg
        self.fetch = fetcher
        self.db = db
        self.log = log
        self.consecutive_failures = 0

    # --- points d'entree optionnels ---
    def fetch_day_matches(self, d: date) -> list:
        return []

    def fetch_odds(self, match) -> list:
        return []

    def fetch_injuries(self, match) -> Optional[dict]:
        return None

    def fetch_lineups(self, match) -> Optional[dict]:
        return None

    def fetch_result(self, match) -> Optional[dict]:
        return None

    def fetch_weather(self, match) -> Optional[dict]:
        return None

    def healthy(self) -> bool:
        return self.consecutive_failures < 8

    def _ok(self):
        self.consecutive_failures = 0

    def _fail(self, err: str = ""):
        self.consecutive_failures += 1
        self.db.record_health(self.name, False, err)

    def _guard(self, fn, *a, **kw):
        """Exécute en avalant les exceptions (une source ne doit jamais casser le pipeline)."""
        try:
            out = fn(*a, **kw)
            if out is not None and out != []:
                self._ok()
            return out
        except Exception as e:  # pragma: no cover
            self.log.exception("Source %s : erreur sur %s", self.name, getattr(fn, "__name__", fn))
            self._fail(repr(e))
            return None


class SourceRouter:
    """Chaine les adapteurs par priorite ; un appel s'arrete au premier succes non vide."""

    def __init__(self, adapters: List[SourceAdapter], log: logging.Logger):
        self.adapters = sorted(adapters, key=lambda a: a.priority)
        self.log = log

    def _call(self, method: str, *args, **kwargs):
        for ad in self.adapters:
            if not ad.healthy():
                continue
            fn = getattr(ad, method, None)
            if fn is None:
                continue
            out = ad._guard(fn, *args, **kwargs)
            if out:
                return out, ad.name
        return None, None

    def day_matches(self, d: date):
        return self._call("fetch_day_matches", d)

    def odds(self, match):
        return self._call("fetch_odds", match)

    def injuries(self, match):
        return self._call("fetch_injuries", match)

    def lineups(self, match):
        return self._call("fetch_lineups", match)

    def result(self, match):
        return self._call("fetch_result", match)

    def weather(self, match):
        """Meteo au lieu du match (premiere source qui repond)."""
        return self._call("fetch_weather", match)

    def news(self, match):
        """Revue de presse rattachee au match (premier adapteur qui repond)."""
        return self._call("fetch_news", match)

    # ---------- unions multi-sources (croisement des plateformes) ----------
    def odds_all(self, match) -> list:
        """Union des cotes de TOUTES les sources saines (pas seulement la 1re) :
        chaque bookmaker/source ajoute une ligne distincte (PK dedup DB), ce qui
        augmente la profondeur du marche et la diversite des lignes cotees."""
        out: list = []
        for ad in self.adapters:
            if not ad.healthy():
                continue
            fn = getattr(ad, "fetch_odds", None)
            if fn is None:
                continue
            rows = ad._guard(fn, match)
            if rows:
                out.extend(rows)
        return out

    def injuries_all(self, match):
        """UNION dedupliquee des indisponibles de toutes les sources saines
        + liste des sources concurantes (corroboration)."""
        maps, names = [], []
        for ad in self.adapters:
            if not ad.healthy():
                continue
            fn = getattr(ad, "fetch_injuries", None)
            if fn is None:
                continue
            data = ad._guard(fn, match)
            if isinstance(data, dict) and data:
                maps.append(data)
                names.append(ad.name)
        if not maps:
            return None, []
        return union_absences(*maps), names

    def result_all(self, match):
        """Tous les avis resultats independants disponibles : [(source, {home_goals, away_goals})]."""
        out: List[tuple] = []
        for ad in self.adapters:
            if not ad.healthy():
                continue
            fn = getattr(ad, "fetch_result", None)
            if fn is None:
                continue
            data = ad._guard(fn, match)
            if isinstance(data, dict) and "home_goals" in data and "away_goals" in data:
                out.append((ad.name, data))
        return out
