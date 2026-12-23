# -*- coding: utf-8 -*-
"""Calibration bayésienne des probabilités du sélecteur (Beta-Binomial).

Chaque pronostic persisté est suivi par bucket de probabilité (bucket = int(p*10)).
À l'issue du match, le hit (1 victoire ; 0.5 si nul sur un 1X2 ; 1/0 pour TOTAL)
met à jour le bucket. adjust(p) = (hits + alpha*p) / (n + alpha) tire la
probabilité vers la fréquence réellement observée du bucket quand l'échantillon
est suffisant (min_n), sinon laisse p inchangée. Objectif : que le bot ne se
remente JAMAIS sur ses propres biais — il apprend de ses envois passés.

Depuis l'audit : la calibration est aussi suivie PAR MARCHÉ (1X2, TOTAL, AH,
BTTS...) — un modèle peut être bien calibré sur le 1X2 et surconfiant sur les
totaux. Le bucket global reste alimenté (rétro-compatible) ; si le marché n'a
pas encore assez d'observations (min_n), adjust() retombe sur le global.
"""
from typing import Optional, Tuple


class Calibrator:
    def __init__(self, db=None, alpha: float = 12.0, min_n: int = 4):
        self.db = db
        self.alpha = float(alpha)
        self.min_n = int(min_n)

    @staticmethod
    def bin_of(p: float) -> int:
        return min(9, max(0, int(float(p) * 10)))

    def stats(self, b: int, market: Optional[str] = None) -> Optional[Tuple[int, float]]:
        """(n, hits) du bucket (par marché si fourni et disponible), ou None."""
        if self.db is None:
            return None
        row = None
        if market is not None:
            try:
                row = self.db.calib_bin_market(market, b)
            except Exception:
                row = None
        if not row:
            try:
                row = self.db.calib_bin(b)
            except Exception:
                return None
        if not row:
            return (0, 0.0)
        try:
            return (int(row[0]), float(row[1]))
        except (TypeError, ValueError, IndexError):
            return None

    def adjust(self, p: float, market: Optional[str] = None) -> float:
        p = min(0.99, max(0.01, float(p)))
        b = self.bin_of(p)
        st = self.stats(b, market)
        if market is not None and st is not None and st[0] < self.min_n:
            # pas assez d'observations sur CE marché : repli sur le bucket global
            g = self.stats(b)
            if g is not None and g[0] > st[0]:
                st = g
        if st is None:
            return p
        n, hits = st
        if n < self.min_n:
            return p
        q = (hits + self.alpha * p) / (n + self.alpha)
        return min(0.99, max(0.01, q))

    def record(self, p: float, hit: float, market: Optional[str] = None) -> None:
        if self.db is None:
            return
        try:
            b = self.bin_of(p)
            self.db.calib_update(b, float(p), float(hit))
            if market is not None:
                self.db.calib_update_market(market, b, float(p), float(hit))
        except Exception:
            pass
