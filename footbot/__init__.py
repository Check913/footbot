# -*- coding: utf-8 -*-
"""FootBot — bot autonome d'analyse et de recommandation de paris football.

Architecture : sources plug-in (SourceAdapter) -> pipeline (decouverte, collecte,
analyse multi-marches) -> moteur (forces d'equipe, Poisson/Dixon-Coles, props,
selecteur) -> push Telegram + stockage SQLite + scheduler 24/7.
"""
__version__ = "1.0.0"
