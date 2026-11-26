# -*- coding: utf-8 -*-
"""Modeles de marches annexes : corners, cartons, tirs — Poisson total
(convolution de deux Poissons) avec lignes quart/entier, blend arbitre."""
import math
from typing import Dict, List, Optional, Tuple

from .goals import split_quarter


def _conv_poisson_total(mu1: float, mu2: float, kmax: int = 40) -> List[float]:
    p1 = [math.exp(-mu1) * mu1 ** k / math.factorial(k) for k in range(kmax + 1)]
    p2 = [math.exp(-mu2) * mu2 ** k / math.factorial(k) for k in range(kmax + 1)]
    tot = [0.0] * (2 * kmax + 1)
    for i, a in enumerate(p1):
        for j, b in enumerate(p2):
            tot[i + j] += a * b
    s = sum(tot)
    return [x / s for x in tot]


def p_over(dist: List[float], line: float) -> Dict[str, float]:
    """OVER/UNDER/PUSH pour une distribution d'un total (lignes quart supportees)."""
    parts = split_quarter(line)
    over = push = under = 0.0
    for sub, w in parts:
        o = pu = 0.0
        for k, p in enumerate(dist):
            if k > sub:
                o += p
            elif abs(k - sub) < 1e-9:
                pu += p
        over += w * o
        push += w * pu
        under += w * (1 - o - pu)
    t = over + under + push
    return {"OVER": over / t, "UNDER": under / t, "PUSH": push / t}


class PropsModel:
    """Agregats attendus pour corners / cartons / tirs du match."""

    def __init__(self, home_profile, away_profile, referee: Optional[dict] = None,
                 referee_weight: float = 0.55):
        self.hp = home_profile
        self.ap = away_profile
        self.ref = referee or {}
        self.rw = referee_weight

    # ---- corners ----
    def corner_mus(self) -> Tuple[float, float]:
        mu_h = (self.hp.corners_for + self.ap.corners_against) / 2.0
        mu_a = (self.ap.corners_for + self.hp.corners_against) / 2.0
        return max(0.5, mu_h), max(0.5, mu_a)

    def corners_dist(self) -> List[float]:
        mh, ma = self.corner_mus()
        return _conv_poisson_total(mh, ma)

    def corners_mean(self) -> float:
        return sum(self.corner_mus())

    # ---- tirs ----
    def shots_mus(self) -> Tuple[float, float]:
        mu_h = (self.hp.shots_for + self.ap.shots_against) / 2.0
        mu_a = (self.ap.shots_for + self.hp.shots_against) / 2.0
        return max(1.0, mu_h), max(1.0, mu_a)

    def shots_dist(self) -> List[float]:
        mh, ma = self.shots_mus()
        return _conv_poisson_total(mh, ma, kmax=50)

    def sot_dist(self) -> List[float]:
        mu_h = (self.hp.sot_for + self.ap.sot_against) / 2.0
        mu_a = (self.ap.sot_for + self.hp.sot_against) / 2.0
        return _conv_poisson_total(max(1.0, mu_h), max(1.0, mu_a), kmax=30)

    # ---- cartons ----
    def yellows_mus(self) -> Tuple[float, float]:
        """Moyennes par equipe, blend arbitre homothetique si connu."""
        th, ta = max(0.3, self.hp.yellows), max(0.3, self.ap.yellows)
        base = th + ta
        ref_ypm = self.ref.get("yellows_per_match")
        if ref_ypm and ref_ypm > 0:
            total = (1 - self.rw) * base + self.rw * (2.0 * float(ref_ypm))
            # repartition proportionnelle aux tendances d'equipe
            share_h = th / base
            return max(0.3, total * share_h), max(0.3, total * (1 - share_h))
        return th, ta

    def yellows_dist(self) -> List[float]:
        mh, ma = self.yellows_mus()
        return _conv_poisson_total(mh, ma, kmax=20)

    def reds_dist(self) -> List[float]:
        base = max(0.05, self.hp.reds) + max(0.05, self.ap.reds)
        ref_rpm = self.ref.get("reds_per_match")
        total = (1 - self.rw) * base + self.rw * (2.0 * float(ref_rpm)) if ref_rpm else base
        return _conv_poisson_total(total * 0.5, total * 0.5, kmax=8)

    def cards_mean(self) -> float:
        return sum(self.yellows_mus())
