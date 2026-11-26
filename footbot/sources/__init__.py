# -*- coding: utf-8 -*-
from .base import SourceAdapter, SourceRouter
from .fdata import FdataSource
from .espn import EspnSource
from .sofascore import SofaSource
from .transfermarkt import TransfermarktSource

__all__ = ["SourceAdapter", "SourceRouter", "FdataSource", "EspnSource",
           "SofaSource", "TransfermarktSource"]


def build_sources(cfg, fetcher_factory, db, log):
    """Construit les adapteurs actifs. fetcher_factory(name) -> Fetcher dedie."""
    adapters = []
    if cfg.get("sources.fdata.enabled", True):
        adapters.append(FdataSource(cfg, fetcher_factory("fdata"), db, log))
    if cfg.get("sources.espn.enabled", True):
        adapters.append(EspnSource(cfg, fetcher_factory("espn"), db, log))
    if cfg.get("sources.sofascore.enabled", True):
        adapters.append(SofaSource(cfg, fetcher_factory("sofascore"), db, log))
    if cfg.get("sources.transfermarkt.enabled", False):
        adapters.append(TransfermarktSource(cfg, fetcher_factory("transfermarkt"), db, log))
    return adapters
