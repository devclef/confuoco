"""A load model that knows the weather and the valves.

A weighted ridge regression of the observed load on the time of day (eight
three-hour blocks), the outdoor trailing mean and, optionally, the radiators'
demand trailing mean. Standard library only.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Sequence
from zoneinfo import ZoneInfo

from .load import SLOT
from .outdoor import trailing_mean
from .settings import Settings
from .store import Reading

MIN_SLOTS = 200
RIDGE = 10.0
DECAY_SLOTS = 960.0          # ten days

_BLOCKS = 8
_OUTDOOR_SCALE = 10.0
_DEMAND_SCALE = 20.0


@dataclass(frozen=True)
class LoadModel:
    mean_kw: float
    blocks: tuple[float, ...]    # 8 values, one per 3 local hours
    outdoor: float               # kW per 10 K, <= 0
    demand: float                # kW per 20 points of demand, >= 0; 0 without


def _finite(v: object) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(v))


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Solve a x = b by Gaussian elimination with partial pivoting."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if m[piv][col] == 0.0:
            raise ValueError("singular matrix")
        m[col], m[piv] = m[piv], m[col]
        p = m[col][col]
        for r in range(col + 1, n):
            f = m[r][col] / p
            if f != 0.0:
                for c in range(col, n + 1):
                    m[r][c] -= f * m[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        acc = m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))
        x[r] = acc / m[r][r]
    return x


def _ridge(rows: Sequence[tuple[list[float], float, float]],
           cols: Sequence[int]) -> list[float]:
    """Coefficients for the columns `cols` of (x, y, w) rows."""
    k = len(cols)
    a = [[0.0] * k for _ in range(k)]
    b = [0.0] * k
    for x, y, w in rows:
        xs = [x[c] for c in cols]
        for i in range(k):
            wi = w * xs[i]
            if wi == 0.0:
                continue
            b[i] += wi * y
            ai = a[i]
            for j in range(k):
                ai[j] += wi * xs[j]
    for i in range(k):
        a[i][i] += RIDGE
    return _solve(a, b)


def fit(observed: Sequence[Reading], outdoor: Sequence[Reading], now: datetime,
        s: Settings, *, demand: Sequence[Reading] | None = None) -> LoadModel | None:
    """The model fitted to `observed`, or None with fewer than MIN_SLOTS rows."""
    start = now - timedelta(days=s.fit_history_days)
    cand = sorted((t, float(kw)) for t, kw in observed
                  if start <= t < now and _finite(kw))
    times = [t for t, _ in cand]
    out_means = trailing_mean(outdoor, times)
    dem_means = (trailing_mean(demand, times) if demand is not None
                 else [0.0] * len(times))
    tz = ZoneInfo(s.timezone)
    picked: list[tuple[datetime, float, float, float]] = []
    for (t, kw), om, dm in zip(cand, out_means, dem_means):
        if om is None or dm is None:
            continue
        picked.append((t, kw, om, dm))
    if len(picked) < MIN_SLOTS:
        return None

    mean_kw = sum(kw for _, kw, _, _ in picked) / len(picked)
    decay = DECAY_SLOTS * SLOT
    rows: list[tuple[list[float], float, float]] = []
    for t, kw, om, dm in picked:
        x = [0.0] * _BLOCKS
        x[t.astimezone(tz).hour // 3] = 1.0
        x.append(om / _OUTDOOR_SCALE)
        if demand is not None:
            x.append(dm / _DEMAND_SCALE)
        rows.append((x, kw - mean_kw, math.exp(-((now - t) / decay))))

    out_col = _BLOCKS
    dem_col = _BLOCKS + 1 if demand is not None else None
    cols = list(range(_BLOCKS)) + [out_col]
    if dem_col is not None:
        cols.append(dem_col)
    while True:
        coef = dict(zip(cols, _ridge(rows, cols)))
        bad = [c for c in cols
               if (c == out_col and coef[c] > 0.0)
               or (c == dem_col and coef[c] < 0.0)]
        if not bad:
            break
        cols = [c for c in cols if c not in bad]

    return LoadModel(
        mean_kw=mean_kw,
        blocks=tuple(coef[i] for i in range(_BLOCKS)),
        outdoor=coef.get(out_col, 0.0),
        demand=coef.get(dem_col, 0.0) if dem_col is not None else 0.0,
    )


def predict(m: LoadModel, slots: Sequence[datetime], outdoor_mean: float,
            s: Settings, *, demand_mean: float | None = None) -> list[float]:
    """kW per slot, never negative, times `load_safety_factor`."""
    tz = ZoneInfo(s.timezone)
    rest = m.outdoor * outdoor_mean / _OUTDOOR_SCALE
    if demand_mean is not None:
        rest += m.demand * demand_mean / _DEMAND_SCALE
    return [
        max(0.0, m.mean_kw + m.blocks[t.astimezone(tz).hour // 3] + rest)
        * s.load_safety_factor
        for t in slots
    ]
