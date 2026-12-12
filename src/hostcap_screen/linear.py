"""Linear (DC) distribution factors and the linear capability estimate.

Distribution factors answer: if a plant at bus b injects 100 MW (balanced by
the same redispatch the screen uses), how many MW appear on each branch?

* Power transfer distribution factors (PTDF) come from the DC power-flow
  matrix of the network (pandapower's makePTDF).
* Redispatch is linearized: with proportional redispatch, each generator's
  share of a small injection is taken from the tool's own redispatch rule;
  with slack redispatch, the slack bus balances the injection.
* After a branch outage, the factors are updated with the standard outage
  formula (line outage distribution factors, extended to outages of several
  branches at once, such as a three-winding transformer):
      DF_post = DF + H[:, M] (I - H[M, M])^-1 DF[M]
  where H = PTDF * Cft is the branch-to-branch transfer matrix and M the
  outaged branches. A generator outage keeps the base-case factors.

The linear estimate of a bus's capability is the smallest injection that
takes any monitored branch to its limit, in the base case or after any
outage, starting from the AC flows with no plant added. It covers thermal
limits only (a DC model has no voltages) and is an estimate: the AC search
always decides the reported capability. It is used to start the AC search
near the answer (fewer load flows, same result) and, with --linear-only, as
a fast first pass on large networks.
"""

from __future__ import annotations

import copy
import logging
import math
import warnings

import numpy as np
import pandapower as pp
from pandapower.pypower.makePTDF import makePTDF
from scipy.sparse import csr_matrix

from .redispatch import proportional_reduction

#: factors smaller than this (MW per MW) are treated as zero
DF_EPS = 1e-3


class LinearModel:
    """DC factors for every candidate bus, in the base case and after each outage."""

    def __init__(self, screener, candidates_idx):
        s = screener
        n = copy.deepcopy(s.base)
        # pandapower's DC solve always checks for numba and logs a notice when
        # it is missing; one small DC solve does not need it, so the notice is muted
        aux_log = logging.getLogger("pandapower.auxiliary")
        level = aux_log.level
        aux_log.setLevel(logging.ERROR)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                pp.rundcpp(n, numba=False)
        finally:
            aux_log.setLevel(level)
        ppc = n._ppc
        lk = n._pd2ppc_lookups
        busmap = lk["bus"]
        nbr = ppc["branch"].shape[0]
        ptdf = makePTDF(ppc["baseMVA"], ppc["bus"], ppc["branch"])          # nbr x nb
        f = np.real(ppc["branch"][:, 0]).astype(int)
        t = np.real(ppc["branch"][:, 1]).astype(int)
        nb = ppc["bus"].shape[0]
        cft = csr_matrix((np.r_[np.ones(nbr), -np.ones(nbr)], (np.r_[f, t], np.r_[np.arange(nbr), np.arange(nbr)])),
                         shape=(nb, nbr))
        self.H = np.asarray(ptdf @ cft)                                       # nbr x nbr

        # branch rows of the pandapower elements
        self.row = {}
        for kind in ("line", "trafo", "impedance"):
            if kind in lk["branch"]:
                a, _ = lk["branch"][kind]
                for j, i in enumerate(n[kind].index):
                    self.row[(kind, int(i))] = a + j

        # redispatch weights (MW withdrawn per MW injected) at generator buses
        w = np.zeros(nb)
        if s.redispatch == "proportional" and len(s.gen_idx):
            d = 1.0
            try:
                shares = (s.p0 - proportional_reduction(s.p0, s.pmin, d)) / d
            except ValueError:
                shares = np.zeros_like(s.p0)
            for g, sh in zip(s.gen_idx, shares):
                w[busmap[int(n.gen.at[g, "bus"])]] += sh
        # anything not taken by redispatch is balanced at the reference bus,
        # whose PTDF column is zero, so it needs no term here
        self.cand = list(candidates_idx)
        cols = np.array([busmap[int(b)] for b in self.cand], dtype=int)
        self.DF = ptdf[:, cols] - (ptdf @ w)[:, None]                         # nbr x ncand

    # ------------------------------------------------------------------
    def outage_rows(self, state):
        """Branch rows taken out by an outage state (empty for base and generator outages)."""
        kind, idx = state
        if kind in ("line", "impedance", "trafo"):
            r = self.row.get((kind, int(idx)))
            return [r] if r is not None else []
        if kind == "trafo3w":
            return []  # filled in by the caller with the winding indices
        return []

    def post_outage(self, rows):
        """Factors after the branches in `rows` are out (None if that splits the network)."""
        if not rows:
            return self.DF
        rows = list(rows)
        out = self._solve_outage(rows)
        if out is None and len(rows) > 1:
            # Tripping every winding of a three-winding transformer leaves its
            # fictitious star bus isolated, so the matrix is singular. With the
            # star bus a dead end, the result equals tripping all but one
            # winding, and the remaining winding carries no flow.
            for keep in range(len(rows)):
                out = self._solve_outage(rows[:keep] + rows[keep + 1:])
                if out is not None:
                    break
        if out is not None:
            out[rows, :] = 0.0
        return out

    def _solve_outage(self, rows):
        A = np.eye(len(rows)) - self.H[np.ix_(rows, rows)]
        if abs(np.linalg.det(A)) < 1e-9:
            return None
        X = np.linalg.solve(A, self.DF[rows, :])
        return self.DF + self.H[:, rows] @ X


def build(screener, labels):
    """Linear factors and estimates for the given bus labels.

    Returns a dict label -> {"est": MW, "bind": (element key, state) or None,
    "top": [ {el, base, n1, n1_state}, ... ]} and the LinearModel.
    """
    s = screener
    from .network import label_to_index
    idx = [label_to_index(s.base, lbl) for lbl in labels]
    lm = LinearModel(s, idx)
    mon = s._mon                    # monitored elements [(kind, i)]
    rows = np.array([lm.row.get(k, -1) for k in mon])
    ok = rows >= 0
    mon = [k for k, o in zip(mon, ok) if o]
    rows = rows[ok]
    ncand = len(idx)
    hi_cap = min(s.pmax, s.headroom)
    est = np.full(ncand, np.inf)
    bind = [None] * ncand
    base_df = lm.DF[rows, :]
    worst_n1 = np.zeros_like(base_df)
    worst_state = np.full(base_df.shape, -1, dtype=int)

    states = [s.BASE] + list(s.contingencies)
    for si, state in enumerate(states):
        fl = s._flows0.get(state)
        if fl is None:
            continue
        if state[0] == "trafo3w":
            orow = [lm.row[("trafo", int(i))] for i in s.t3w[state[1]] if ("trafo", int(i)) in lm.row]
        else:
            orow = lm.outage_rows(state) if state != s.BASE else []
        D = lm.post_outage(orow)
        if D is None:
            continue
        D = D[rows, :]
        if state != s.BASE and orow:
            better = np.abs(D) > np.abs(worst_n1) + 1e-12
            worst_n1 = np.where(better, D, worst_n1)
            worst_state = np.where(better, si, worst_state)
        sel = np.array([fl["pos"].get(k, -1) for k in mon])
        have = sel >= 0
        if not have.any():
            continue
        P0 = np.where(have, fl["p"][sel], 0.0)
        Q0 = np.where(have, fl["q"][sel], 0.0)
        S0 = np.where(have, fl["s"][sel], 0.0)
        Slim = np.where(have, fl["slim"][sel], np.inf)
        pre = S0 > Slim
        if s.crit.preexisting_policy == "ignore":
            Slim = np.where(pre, np.inf, Slim)
        else:   # a pre-existing overload may grow only by the tolerance
            Slim = np.where(pre, S0 + fl["tol"][sel], Slim)
        Plim = np.sqrt(np.maximum(Slim ** 2 - Q0 ** 2, 0.0))
        Dp = D
        room = np.where(Dp > 0, Plim[:, None] - P0[:, None], Plim[:, None] + P0[:, None])
        with np.errstate(divide="ignore", invalid="ignore"):
            x = np.where(np.abs(Dp) > DF_EPS, room / np.abs(Dp), np.inf)
        x = np.where(have[:, None], x, np.inf)
        x = np.maximum(x, 0.0)
        j = np.argmin(x, axis=0)
        xm = x[j, np.arange(ncand)]
        upd = xm < est
        for c in np.where(upd)[0]:
            bind[c] = (mon[j[c]], state)
        est = np.where(upd, xm, est)

    out = {}
    for c, lbl in enumerate(labels):
        mag = np.maximum(np.abs(base_df[:, c]), np.abs(worst_n1[:, c]))
        order = np.argsort(-mag)[:10]
        top = []
        for r in order:
            if mag[r] < 0.005:
                break
            st = states[worst_state[r, c]] if worst_state[r, c] >= 0 else None
            top.append({"el": mon[r], "base": float(base_df[r, c]), "n1": float(worst_n1[r, c]), "n1_state": st})
        e = float(min(est[c], hi_cap)) if np.isfinite(est[c]) else float(hi_cap)
        out[str(lbl)] = {"est": e, "bind": bind[c] if np.isfinite(est[c]) and est[c] <= hi_cap else None, "top": top}
    return out, lm
