# -*- coding: utf-8 -*-
"""Equipe d'agents IA + conscience du bot footbot.

build_team(cfg, db, log, router) -> AgentTeam | None (si agents.enabled=false).
Les agents ne reseauisent QUE sur des donnees reelles deja collectees ou des
APIs publiques deja integrees : aucune donnee inventee, jamais.
"""
from .base import AgentFinding, BaseAgent
from .team import AgentTeam


def build_team(cfg, db, log, router=None):
    if not bool(cfg.get("agents.enabled", True)):
        return None
    try:
        return AgentTeam(cfg, db, log, router)
    except Exception as e:
        log.warning("Impossible de construire l'equipe d'agents : %r", e)
        return None
