# -*- coding: utf-8 -*-
"""Modèle d'impact des absences sur les expectations de buts.

Hypothèse calibrée et bornée : chaque indisponible « sérieux » coûte ~3 % de
production offensive à son équipe et « soulage » l'adversaire d'environ 1.5 %.
Les facteurs sont clampés à [0.88, 1.10] : les listes d'indisponibles publiques
étant souvent incomplètes, on refuse les extrapolations absurdes (un match n'est
JAMAIS re-pondéré au-delà de +-10/12 %). Un statut « questionable » compte pour
moitié."""
from typing import Optional

W_MISSING = 0.030
W_RELIEF = 0.015
LO, HI = 0.88, 1.10

_HARD = ("out", "suspend", "injur", "injur", "doubt", "ill")
_SOFT = ("question", "day-to-day", "doubtful")


def absence_factors(missing_home, missing_away,
                    w_missing: float = W_MISSING, w_relief: float = W_RELIEF):
    """-> (facteur_attaquant_domicile, facteur_attaquant_extérieur).
    Les poids sont configurables (absences.w_missing / absences.w_relief).
    Accepte des demi-absences (0.5 = joueur "questionable") : la troncature
    int() effaçait ces demi-absences et faussait le modèle."""
    try:
        mh = max(0.0, float(missing_home or 0))
        ma = max(0.0, float(missing_away or 0))
    except (TypeError, ValueError):
        return 1.0, 1.0
    w_missing = max(0.0, float(w_missing))
    w_relief = max(0.0, float(w_relief))
    f_home = min(HI, max(LO, 1.0 - w_missing * mh + w_relief * ma))
    f_away = min(HI, max(LO, 1.0 - w_missing * ma + w_relief * mh))
    return f_home, f_away


def count_absences(injuries: Optional[dict], team_norm: str) -> float:
    """Nombre pondéré d'indisponibles d'une équipe (float : un joueur
    "questionable" vaut 0.5 ; l'arrondi bancaire de round() faisait perdre
    les demi-absences, ex. 2.5 -> 2).

    injuries : {team_norm: [{"player": ..., "status": ...}, ...]} (sortie des
    adapteurs, déjà fusionnée en UNION par crossref.union_absences)."""
    if not isinstance(injuries, dict) or not team_norm:
        return 0.0
    entries = injuries.get(team_norm) or []
    n = 0.0
    for e in entries:
        st = str((e or {}).get("status") or "").lower()
        if any(w in st for w in _HARD):
            n += 1.0
        elif any(w in st for w in _SOFT):
            n += 0.5
    return n
