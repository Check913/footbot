# -*- coding: utf-8 -*-
"""Calibration bayésienne des probabilités du sélecteur (Beta-Binomial).

Chaque pronostic persisté est suivi par bucket de probabilité (bucket = int(p*10)).
À l'issue du match, le hit (1 victoire ; 0.5 si nul sur un 1X2 ; 1/0 pour TOTAL)
met à jour le bucket. adjust(p) = (hits + alpha*p) / (n + alpha) tire la
probabilité vers la fréquence réellement observée du bucket quand l'échantillon
est suffisant (min_n), sinon laisse p inchangée. Objectif : que le bot ne se
remente JAMAIS sur ses propres biais — il apprend de ses envois passés."""
from typing import Optional, Tuple


class Calibrator:
    def __init__(self, db=None, alpha: float = 12.0, min_n: int = 4):
        self.db = db
        self.alpha = float(alpha)
        self.min_n = int(min_n)

    @staticmethod
    def bin_of(p: float) -> int:
        return min(9, max(0, int(float(p) * 10)))

    def stats(self, b: int) -> Optional[Tuple[int, float]]:
        """(n, hits) du bucket, ou None si DB/table indisponible."""
        if self.db is None:
            return None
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

    def adjust(self, p: float) -> float:
        p = min(0.99, max(0.01, float(p)))
        st = self.stats(self.bin_of(p))
        if st is None:
            return p
        n, hits = st
        if n < self.min_n:
            return p
        q = (hits + self.alpha * p) / (n + self.alpha)
        return min(0.99, max(0.01, q))

    def record(self, p: float, hit: float) -> None:
        if self.db is None:
            return
        try:
            self.db.calib_update(self.bin_of(p), float(p), float(hit))
        except Exception:
            pass
