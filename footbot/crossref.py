# -*- coding: utf-8 -*-
"""Croisement multi-sources (corroboration) et fusion des données disjointes.

Principe : le MÊME fait observé par N sources indépendantes est bien plus fiable
que par une seule — bonus de confiance progressif, plafonné (on ne fabrique pas
de certitude). Les listes d'indisponibles sont fusionnées en UNION : un joueur
repéré par une seule source reste pris en compte ; les doublons (même joueur)
sont dédupliqués par nom normalisé."""
from datetime import timedelta
from typing import Dict, List, Optional

BONUS_PER_KIND = 0.04
BONUS_CAP = 0.08

TOLERANCE = timedelta(minutes=15)


def corroboration_bonus(kinds: int) -> float:
    """kinds = nombre de kinds de sources DISTINCTS corroborant le même fait."""
    if kinds <= 1:
        return 0.0
    return min(BONUS_CAP, BONUS_PER_KIND * (kinds - 1))


def union_absences(*maps) -> Dict[str, List[dict]]:
    """Fusionne plusieurs {team_norm: [{player, status}, ...]} en UNION dédupliquée."""
    out: Dict[str, List[dict]] = {}
    for m in maps:
        if not isinstance(m, dict):
            continue
        for team, lst in m.items():
            if not lst:
                continue
            bucket = out.setdefault(team, [])
            seen = {str((e or {}).get("player") or "").lower() for e in bucket}
            for e in lst or []:
                e = e or {}
                name = str(e.get("player") or "").lower()
                if name and name in seen:
                    continue
                bucket.append(dict(e))
                if name:
                    seen.add(name)
    return out


def kickoff_agreement(kickoffs) -> int:
    """Nombre de sources d'accord sur l'heure de coup d'envoi (tolérance 15 min ;
    l'heure la PLUS TÔT devient la référence — prudence par défaut)."""
    base = None
    agree = 0
    for ko in kickoffs:
        if ko is None:
            continue
        if base is None:
            base, agree = ko, 1
            continue
        if abs(ko - base) <= TOLERANCE:
            agree += 1
            if ko < base:
                base = ko
        elif ko < base:
            base, agree = ko, 1
    return agree
