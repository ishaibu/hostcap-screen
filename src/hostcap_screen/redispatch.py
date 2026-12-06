"""Redispatch of existing synchronous generation to balance the new injection.

Proportional mode: every in-service generator in net.gen is reduced in
proportion to its present output, never below its minimum output (min_p_mw).
Output freed by a unit that reaches its minimum is shared by the others.
The slack source (ext_grid) is left to pick up only the change in losses.

Slack mode: no generator is changed; the slack source absorbs everything.
"""

from __future__ import annotations

import numpy as np

REDISPATCH_MODES = ("proportional", "slack")


def redispatch_headroom(p0: np.ndarray, pmin: np.ndarray) -> float:
    """Total MW that proportional redispatch can remove."""
    return float(np.sum(np.maximum(p0 - pmin, 0.0)))


def proportional_reduction(p0: np.ndarray, pmin: np.ndarray, delta_mw: float, tol: float = 1e-9) -> np.ndarray:
    """Return new outputs after removing delta_mw in proportion to output.

    Raises ValueError if delta_mw exceeds the available headroom.
    """
    p0 = np.asarray(p0, dtype=float)
    pmin = np.asarray(pmin, dtype=float)
    if delta_mw < 0:
        raise ValueError("delta_mw must be zero or positive")
    headroom = redispatch_headroom(p0, pmin)
    if delta_mw > headroom + 1e-6:
        raise ValueError(f"Redispatch of {delta_mw:.1f} MW exceeds headroom of {headroom:.1f} MW")

    p = p0.copy()
    remaining = float(delta_mw)
    active = (p - pmin) > tol
    for _ in range(len(p) + 1):
        if remaining <= tol or not active.any():
            break
        weights = np.where(active, np.maximum(p, 0.0), 0.0)
        if weights.sum() <= tol:          # units at zero output: share by headroom instead
            weights = np.where(active, p - pmin, 0.0)
        cut = remaining * weights / weights.sum()
        room = p - pmin
        over = active & (cut > room)
        if over.any():                    # clip those units at minimum, loop again
            remaining -= float(room[over].sum())
            p[over] = pmin[over]
            active &= ~over
            continue
        p -= cut
        remaining = 0.0
    if remaining > 1e-6:
        raise ValueError("Redispatch did not converge")  # should not happen after headroom check
    return p


def proportional_pickup(p: np.ndarray, pmax: np.ndarray, weight: np.ndarray, delta_mw: float, tol: float = 1e-9) -> np.ndarray:
    """Raise outputs by up to delta_mw, shared in proportion to `weight`
    (unit rating), never above pmax. MW that no unit can take is left for
    the slack source. Returns the new outputs."""
    p = np.asarray(p, dtype=float).copy()
    pmax = np.asarray(pmax, dtype=float)
    w = np.asarray(weight, dtype=float)
    remaining = max(float(delta_mw), 0.0)
    active = (pmax - p) > tol
    for _ in range(len(p) + 1):
        if remaining <= tol or not active.any():
            break
        ww = np.where(active, w, 0.0)
        if ww.sum() <= tol:
            ww = np.where(active, pmax - p, 0.0)
        add = remaining * ww / ww.sum()
        room = pmax - p
        over = active & (add > room)
        if over.any():
            remaining -= float(room[over].sum())
            p[over] = pmax[over]
            active &= ~over
            continue
        p += add
        remaining = 0.0
    return p
