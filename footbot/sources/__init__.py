# -*- coding: utf-8 -*-
from .base import SourceAdapter, SourceRouter
from .fdata import FdataSource
from .espn import EspnSource
from .sofascore import SofaSource
from .transfermarkt import TransfermarktSource
from .clubelo import ClubEloSource
from .understat import UnderstatSource
from .openligadb import OpenLigaDBSource
from .thesportsdb import TheSportsDBSource
from .fbref import FbrefSource
from .news import NewsSource
from .pinnacle import PinnacleSource
from .betclic import BetclicSource
from .weather import WeatherSource

__all__ = ["SourceAdapter", "SourceRouter", "FdataSource", "EspnSource",
           "SofaSource", "TransfermarktSource", "ClubEloSource",
           "UnderstatSource", "OpenLigaDBSource", "TheSportsDBSource",
           "FbrefSource", "NewsSource", "PinnacleSource", "BetclicSource",
           "WeatherSource"]


def _tuned(cfg, fetcher_factory, name):
    """Fetcher dedie AVEC surcharges par source (sources.<name>.timeout_s /
    retries / min_interval_s) : les hotes lents (ClubElo) ne bloquent plus le
    pipeline a timeout global."""
    f = fetcher_factory(name)
    for attr, key in (("timeout", "timeout_s"), ("retries", "retries"),
                      ("min_interval", "min_interval_s"),
                      ("backoff", "backoff_base_s")):
        v = cfg.get(f"sources.{name}.{key}")
        if v is not None:
            try:
                setattr(f, attr, v)
            except Exception:
                pass
    return f


def build_sources(cfg, fetcher_factory, db, log):
    """Construit les adapteurs actifs. fetcher_factory(name) -> Fetcher dedie."""
    adapters = []
    if cfg.get("sources.fdata.enabled", True):
        adapters.append(FdataSource(cfg, _tuned(cfg, fetcher_factory, "fdata"), db, log))
    if cfg.get("sources.espn.enabled", True):
        adapters.append(EspnSource(cfg, _tuned(cfg, fetcher_factory, "espn"), db, log))
    if cfg.get("sources.sofascore.enabled", True):
        adapters.append(SofaSource(cfg, _tuned(cfg, fetcher_factory, "sofascore"), db, log))
    if cfg.get("sources.transfermarkt.enabled", False):
        adapters.append(TransfermarktSource(cfg, _tuned(cfg, fetcher_factory, "transfermarkt"), db, log))
    # --- nouvelles plateformes (multi-sources) ---
    if cfg.get("sources.clubelo.enabled", True):
        adapters.append(ClubEloSource(cfg, _tuned(cfg, fetcher_factory, "clubelo"), db, log))
    if cfg.get("sources.understat.enabled", True):
        adapters.append(UnderstatSource(cfg, _tuned(cfg, fetcher_factory, "understat"), db, log))
    if cfg.get("sources.openligadb.enabled", True):
        adapters.append(OpenLigaDBSource(cfg, _tuned(cfg, fetcher_factory, "openligadb"), db, log))
    if cfg.get("sources.thesportsdb.enabled", True):
        adapters.append(TheSportsDBSource(cfg, _tuned(cfg, fetcher_factory, "thesportsdb"), db, log))
    if cfg.get("sources.fbref.enabled", True):
        adapters.append(FbrefSource(cfg, _tuned(cfg, fetcher_factory, "fbref"), db, log))
    if cfg.get("sources.news.enabled", True):
        adapters.append(NewsSource(cfg, _tuned(cfg, fetcher_factory, "news"), db, log))
    # --- Pinnacle : cotes reelles multi-marches (1X2, totaux, AH, TT, corners, BTTS) ---
    if cfg.get("sources.pinnacle.enabled", True):
        adapters.append(PinnacleSource(cfg, _tuned(cfg, fetcher_factory, "pinnacle"), db, log))
    # --- Betclic : cotes 1X2 reelles (page publique football, JSON ng-state) ---
    if cfg.get("sources.betclic.enabled", True):
        adapters.append(BetclicSource(cfg, _tuned(cfg, fetcher_factory, "betclic"), db, log))
    # --- meteo Open-Meteo : pluie/vent/temperature au stade, a l'heure du KO ---
    if cfg.get("sources.weather.enabled", True):
        adapters.append(WeatherSource(cfg, _tuned(cfg, fetcher_factory, "weather"), db, log))
    return adapters
