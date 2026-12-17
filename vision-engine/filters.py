"""One Euro Filter (Casiez et al., CHI 2012) em Python puro (espelha filters.rs)."""

from __future__ import annotations

import math


class OneEuroFilter:
    def __init__(self, min_cutoff: float = 1.0, beta: float = 0.0, d_cutoff: float = 1.0):
        self.min_cutoff = float(min_cutoff)
        self.beta = float(beta)
        self.d_cutoff = float(d_cutoff)
        self._x_prev: float | None = None
        self._dx_prev = 0.0
        self._t_prev: float | None = None

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2.0 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / max(dt, 1e-5))

    def filter(self, x: float, t: float) -> float:
        dt = 1.0 / 60.0 if self._t_prev is None else max(t - self._t_prev, 1e-4)
        self._t_prev = t
        dx = 0.0 if self._x_prev is None else (x - self._x_prev) / dt
        ad = self._alpha(self.d_cutoff, dt)
        dx_hat = ad * dx + (1.0 - ad) * self._dx_prev
        cutoff = self.min_cutoff + self.beta * abs(dx_hat)
        a = self._alpha(cutoff, dt)
        x_hat = x if self._x_prev is None else a * x + (1.0 - a) * self._x_prev
        self._x_prev = x_hat
        self._dx_prev = dx_hat
        return x_hat


class OneEuroVec3:
    def __init__(self, min_cutoff: float = 1.2, beta: float = 0.04):
        self._filters = [OneEuroFilter(min_cutoff, beta) for _ in range(3)]

    def filter(self, v, t: float) -> list[float]:
        return [self._filters[i].filter(float(v[i]), t) for i in range(3)]
