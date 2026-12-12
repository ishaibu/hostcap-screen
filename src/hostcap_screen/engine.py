"""Core screening engine: transmission injection capability at each bus.

For each candidate bus, a new generating plant is added and its output is
increased until a thermal or voltage limit is violated in the base case or
in any single line/transformer outage (N-1). A bisection search finds the
largest output (within a tolerance) with no new or worsened violations.
"""

from __future__ import annotations

import copy
import re
import math
import time
import warnings
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandapower as pp
import pandapower.topology as top

from .criteria import Criteria
from .network import candidate_labels, label_to_index, voltage_controlled_buses
from .redispatch import REDISPATCH_MODES, proportional_pickup, proportional_reduction, redispatch_headroom

try:  # numba makes pandapower much faster but is optional
    import numba  # noqa: F401
    HAS_NUMBA = True
except ImportError:  # pragma: no cover
    HAS_NUMBA = False

REACTIVE_MODES = ("unity", "voltage")
BASE = ("base", None)


@dataclass
class Violation:
    kind: str            # "voltage_low", "voltage_high", "thermal_line", "thermal_trafo", "non_convergence"
    element: str         # readable element name
    condition: str       # "Base case" or outage name
    value: float         # per unit or percent
    limit: float
    severity: float      # exceedance normalized by the limit (for ranking)
    element_id: str = "" # "bus:<label>", "line:<index>", "trafo:<index>"
    outage_id: str = ""  # "" for the base case, else "line:<index>", "trafo:<index>" or "gen:<index>"
    flow_from: str = ""  # thermal only: label of the bus the active power flows from
    rating: str = ""     # thermal only: rating the loading is measured against ("RATEA", "RATEB", ...)

    def as_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class BusResult:
    bus: str
    capability_mw: float
    status: str
    binding: Optional[Violation] = None
    violations_at_limit: list = field(default_factory=list)
    plant_q_mvar: Optional[float] = None
    plant_q_limited: bool = False
    warnings: list = field(default_factory=list)
    runtime_s: float = 0.0
    next_mw: Optional[float] = None       # capability if the binding element were upgraded
    next_binding: Optional[Violation] = None
    next_note: str = ""


@dataclass
class ClusterResult:
    """Plants at several buses screened together (an interconnection cluster)."""
    name: str
    plants: dict                      # bus label -> requested MW
    requested_mw: float
    fits: bool = False                # do the requested sizes fit together?
    violations_at_request: list = field(default_factory=list)
    capability_mw: float = 0.0        # largest total keeping the requested size ratio
    shares: dict = field(default_factory=dict)   # bus label -> MW at capability_mw
    binding: Optional[Violation] = None
    status: str = ""
    solo: dict = field(default_factory=dict)     # bus label -> capability screened alone
    shared: list = field(default_factory=list)   # branches the plants load in the same direction
    warnings: list = field(default_factory=list)
    runtime_s: float = 0.0


class Screener:
    def __init__(
        self,
        net,
        criteria: Criteria,
        redispatch: str = "proportional",
        reactive: str = "voltage",
        pf_limit: float = 0.95,
        pmax_mw: float = 2000.0,
        tol_mw: float = 1.0,
        include_gen_outages: bool = True,
        next_limit: bool = True,
        enforce_q_limits: bool = True,
        use_linear: bool = True,
    ):
        if redispatch not in REDISPATCH_MODES:
            raise ValueError(f"redispatch must be one of {REDISPATCH_MODES}")
        if reactive not in REACTIVE_MODES:
            raise ValueError(f"reactive must be one of {REACTIVE_MODES}")
        if not (0.0 < pf_limit <= 1.0):
            raise ValueError("pf_limit must be in (0, 1]")
        if pmax_mw <= 0 or tol_mw <= 0 or tol_mw >= pmax_mw:
            raise ValueError("Require 0 < tol_mw < pmax_mw")
        criteria.validate()

        self.crit = criteria
        self.redispatch = redispatch
        self.reactive = reactive
        self.pf_limit = pf_limit
        self.q_per_mw = math.tan(math.acos(pf_limit))
        self.pmax = float(pmax_mw)
        self.tol = float(tol_mw)
        self.base = copy.deepcopy(net)
        self.next_limit = next_limit
        # Generator reactive power limits are enforced in every load flow by
        # default, as in a PSS/E power flow and in the .raw import check.
        self.enforce_q = bool(enforce_q_limits)
        for col, fill in (("min_q_mvar", -1e9), ("max_q_mvar", 1e9)):
            if col not in self.base.gen:
                self.base.gen[col] = fill
            self.base.gen[col] = self.base.gen[col].astype(float).fillna(fill)
        self.t3w = {}                  # three-winding transformer id -> its winding (trafo) indices
        self.vc_buses = voltage_controlled_buses(self.base)

        # Slack generators set the system reference and balance the rest, so
        # they are never redispatched, used for pickup, or tripped.
        gen_on = self.base.gen.in_service.astype(bool)
        if "slack" in self.base.gen:
            gen_on &= ~self.base.gen["slack"].fillna(False).astype(bool)
        self.gen_idx = self.base.gen.index[gen_on.values]
        self.slack_gen_idx = list(self.base.gen.index[self.base.gen.in_service.astype(bool) & ~gen_on])
        self.p0 = self.base.gen.loc[self.gen_idx, "p_mw"].to_numpy(float)
        pmin = self.base.gen.loc[self.gen_idx, "min_p_mw"] if "min_p_mw" in self.base.gen else None
        self.pmin = np.zeros_like(self.p0) if pmin is None else np.nan_to_num(pmin.to_numpy(float), nan=0.0)
        self.headroom = redispatch_headroom(self.p0, self.pmin) if redispatch == "proportional" else math.inf
        g = self.base.gen
        if "max_p_mw" not in g:
            g["max_p_mw"] = g["p_mw"]
        g["max_p_mw"] = g["max_p_mw"].fillna(g["p_mw"])
        sn = g["sn_mva"] if "sn_mva" in g else None
        if sn is not None and sn.loc[self.gen_idx].notna().all() and (sn.loc[self.gen_idx] > 0).all():
            self.gen_rating, self.pickup_basis = sn.astype(float), "machine MVA rating"
        else:
            self.gen_rating, self.pickup_basis = g["max_p_mw"].clip(lower=0.0).astype(float), "maximum MW"
        self.include_gen_outages = include_gen_outages

        if not self._runpp(self.base):
            raise RuntimeError("Base case load flow does not converge with no plant added")
        self.ref_vm = self.base.res_bus.vm_pu.copy()

        self.contingencies, self.skipped = self._build_contingencies()
        self.reference = {}           # state -> {key: exceedance}
        self.reference[BASE] = self._violation_map(self.base, BASE)[1]
        for state in list(self.contingencies):
            self._apply_outage(self.base, state, out=True)
            ok = self._runpp(self.base)
            if ok:
                self.reference[state] = self._violation_map(self.base, state)[1]
            self._apply_outage(self.base, state, out=False)
            if not ok:
                self.contingencies.remove(state)
                self.skipped.append((self.state_name(state), "Load flow does not converge even with 0 MW added; review in a detailed study"))
        self._runpp(self.base)  # leave base solved
        self._order = list(self.contingencies)
        self._ignore = set()           # element keys treated as upgraded (next-limit search)
        self.preexisting = []          # pre-existing violations at 0 MW, for reporting
        self.BASE = BASE
        self._mon, self._flows0 = [], {}
        for state in [BASE] + self.contingencies:
            self._apply_outage(self.base, state, out=True)
            self._runpp(self.base)
            self.preexisting.extend(v for _, v in self._violation_map(self.base, state)[0])
            self._capture_flows(self.base, state)
            self._apply_outage(self.base, state, out=False)
        self._runpp(self.base)
        self.linear = {}               # bus label -> linear estimate and factors (see linear.py)
        self.linear_note = ""
        self.use_linear = bool(use_linear)

    # ------------------------------------------------------------------ helpers
    def _runpp(self, net) -> bool:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                pp.runpp(net, numba=HAS_NUMBA, max_iteration=30, enforce_q_lims=self.enforce_q)
            return True
        except pp.LoadflowNotConverged:
            return False

    def _oid(self, state) -> str:
        """Map ids of the element(s) taken out by an outage; '' for the base case."""
        kind, idx = state
        if kind == "base":
            return ""
        if kind == "trafo3w":
            return ",".join(f"trafo:{i}" for i in self.t3w[idx])
        return f"{kind}:{idx}"

    def _lbl(self, bus_idx) -> str:
        return str(self.base.bus.at[int(bus_idx), "label"])

    def state_name(self, state) -> str:
        kind, idx = state
        if kind == "base":
            return "Base case"
        if kind == "gen":
            return f"Outage of generator at bus {self._lbl(self.base.gen.at[idx, 'bus'])} (#{idx})"
        if kind == "line":
            row = self.base.line.loc[idx]
            return f"Outage of line {self._lbl(row.from_bus)}-{self._lbl(row.to_bus)} (#{idx})"
        if kind == "trafo3w":
            return f"Outage of three-winding transformer {idx}"
        if kind == "impedance":
            row = self.base.impedance.loc[idx]
            return f"Outage of branch {self._lbl(row.from_bus)}-{self._lbl(row.to_bus)} (impedance #{idx})"
        row = self.base.trafo.loc[idx]
        return f"Outage of transformer {self._lbl(row.hv_bus)}-{self._lbl(row.lv_bus)} (#{idx})"

    def _build_contingencies(self):
        """Lines, transformers and (optionally) generators.

        Branch outages that island buses are skipped. When the island holds
        only generator buses with no load, the outage is equivalent to losing
        those generators, which the generator outages cover.
        """
        cons, skipped = [], []
        candidates = [("line", i) for i in self.base.line.index[self.base.line.in_service]]
        # A three-winding transformer is modeled as three windings joined at a star
        # bus (PSS/E import). It trips as one element, so its windings form one outage.
        for i in self.base.trafo.index[self.base.trafo.in_service]:
            m = re.match(r"^transformer (.+) winding \d+$", str(self.base.trafo.at[i, "name"]))
            if m:
                self.t3w.setdefault(m.group(1), []).append(i)
            else:
                candidates.append(("trafo", i))
        candidates += [("trafo3w", tid) for tid in self.t3w]
        if len(self.base.impedance):
            candidates += [("impedance", i) for i in self.base.impedance.index[self.base.impedance.in_service]]
        load_buses = set(self.base.load.loc[self.base.load.in_service & (self.base.load.p_mw.abs() > 0), "bus"].astype(int))
        gen_buses = set(self.base.gen.loc[self.gen_idx, "bus"].astype(int))
        fictitious = {b for b, nm in zip(self.base.bus.index, self.base.bus["name"]) if str(nm).startswith("star ")}
        for state in candidates:
            self._apply_outage(self.base, state, out=True)
            # Star buses of three-winding transformers are internal model points:
            # cutting one off when its own transformer trips is not islanding.
            unsupplied = set(top.unsupplied_buses(self.base)) - fictitious
            self._apply_outage(self.base, state, out=False)
            if not unsupplied:
                cons.append(state)
                continue
            names = ", ".join(sorted((self._lbl(b) for b in unsupplied), key=lambda s: (len(s), s)))
            if len(unsupplied) > len(self.base.bus) / 2:
                why = f"Separates the slack source from most of the system ({len(unsupplied)} buses)"
            elif self.include_gen_outages and unsupplied <= gen_buses and not (unsupplied & load_buses):
                why = f"Islands generator bus(es) {names}; covered by the generator outage(s) studied"
            else:
                why = f"Islands bus(es) {names}"
            skipped.append((self.state_name(state), why))
        if self.include_gen_outages:
            cons += [("gen", i) for i in self.gen_idx]
            for i in self.slack_gen_idx:
                skipped.append((self.state_name(("gen", i)), "Slack generator (system reference) is not tripped"))
        return cons, skipped

    def _apply_outage(self, net, state, out: bool) -> None:
        """Take an element out of service (out=True) or restore it (out=False).

        Generator outage: the unit's output is picked up by the other original
        units in proportion to their rating (max_p_mw), capped at their maximum,
        as with equal-droop governor response. The slack source covers any
        remainder and the change in losses. The new plant never picks up.
        """
        kind, idx = state
        if kind == "base":
            return
        if kind == "trafo3w":
            net.trafo.loc[self.t3w[idx], "in_service"] = not out
            return
        if kind != "gen":
            getattr(net, kind).at[idx, "in_service"] = not out
            return
        if out:
            self._saved_p = net.gen.loc[self.gen_idx, "p_mw"].to_numpy(float).copy()
            lost = float(net.gen.at[idx, "p_mw"])
            net.gen.at[idx, "in_service"] = False
            others = [g for g in self.gen_idx if g != idx]
            p = net.gen.loc[others, "p_mw"].to_numpy(float)
            pmax = net.gen.loc[others, "max_p_mw"].to_numpy(float)
            net.gen.loc[others, "p_mw"] = proportional_pickup(p, pmax, self.gen_rating[others].to_numpy(float), lost)
        else:
            net.gen.at[idx, "in_service"] = True
            net.gen.loc[self.gen_idx, "p_mw"] = self._saved_p

    # ------------------------------------------------------------ violations
    def _violation_map(self, net, state):
        """Return ([(key, Violation)], {key: exceedance}) for a solved network."""
        contingency = state != BASE
        cond = self.state_name(state)
        oid = self._oid(state)
        viols, emap = [], {}

        vm = net.res_bus.vm_pu
        for b in net.bus.index:
            v = vm.at[b]
            vn = float(net.bus.at[b, "vn_kv"])
            if not net.bus.at[b, "in_service"] or np.isnan(v) or vn < self.crit.monitor_min_kv:
                continue
            if "hc_monitor" in net.bus.columns and not bool(net.bus.at[b, "hc_monitor"]):
                continue
            lbl = self._lbl(b)
            vmin, vmax = self.crit.voltage_limits(lbl, vn, contingency)
            if v < vmin - 1e-9:
                key = ("vlow", b)
                emap[key] = vmin - v
                viols.append((key, Violation("voltage_low", f"Bus {lbl}", cond, float(v), vmin, (vmin - v) / vmin, f"bus:{lbl}", oid)))
            elif v > vmax + 1e-9:
                key = ("vhigh", b)
                emap[key] = v - vmax
                viols.append((key, Violation("voltage_high", f"Bus {lbl}", cond, float(v), vmax, (v - vmax) / vmax, f"bus:{lbl}", oid)))

        for kind, tbl, res, a, b, pcol in (
            ("line", net.line, net.res_line, "from_bus", "to_bus", "p_from_mw"),
            ("trafo", net.trafo, net.res_trafo, "hv_bus", "lv_bus", "p_hv_mw"),
        ):
            mon = tbl["hc_monitor"].fillna(True).astype(bool) if "hc_monitor" in tbl else None
            for i in tbl.index[tbl.in_service]:
                if mon is not None and not mon.at[i]:
                    continue
                scale, lim, rname = self._thermal_basis(tbl, i, contingency)
                load = res.at[i, "loading_percent"] * scale
                if np.isnan(load) or load <= lim + 1e-9:
                    continue
                key = (kind, i)
                emap[key] = load - lim
                name = ("Line " if kind == "line" else "Transformer ") + f"{self._lbl(tbl.at[i, a])}-{self._lbl(tbl.at[i, b])} (#{i})"
                src = tbl.at[i, a] if res.at[i, pcol] >= 0 else tbl.at[i, b]
                viols.append((key, Violation(f"thermal_{kind}", name, cond, float(load), lim, (load - lim) / lim,
                                             f"{kind}:{i}", oid, self._lbl(src), rname)))
        return viols, emap

    def _thermal_basis(self, tbl, i, contingency: bool):
        """(scale, limit %, rating name) for one branch.

        pandapower's loading_percent times `scale` is the loading in percent
        of the rating that applies (RATEA in the base case; RATEB or RATEC
        after an outage when the PSS/E case has it), and `limit %` is the
        allowed loading in percent of that rating.
        """
        scale = 1.0
        if "hc_rating_mva" in tbl:
            r = tbl.at[i, "hc_rating_mva"]
            if np.isfinite(r) and r > 0:
                scale = float(tbl.at[i, "sn_mva"]) / float(r)            # percent of the PSS/E RATEA
        psse = "hc_ratio_b" in tbl
        lim = self.crit.thermal_limit_pct(contingency)
        rname = "RATEA" if psse else "rating"
        if contingency and psse:
            rset = self.crit.contingency_rating
            if self.crit.emergency_rating_pct_of_normal != 100.0:
                rname = "RATEA x emergency %"
            col = f"hc_ratio_{rset.lower()}"
            if rset in ("B", "C") and col in tbl:
                ratio = tbl.at[i, col]
                if np.isfinite(ratio) and ratio > 0:
                    scale /= float(ratio)                              # percent of RATEB (or RATEC)
                    lim, rname = self.crit.thermal_contingency_pct, "RATE" + rset
        return scale, lim, rname

    def _capture_flows(self, net, state) -> None:
        """Store the solved 0 MW branch flows of a state for the linear model."""
        contingency = state != BASE
        pos, P, Q, S, SL, TL = {}, [], [], [], [], []
        for kind, tbl, res, fb, pcol, qcol, vcol in (
            ("line", net.line, net.res_line, "from_bus", "p_from_mw", "q_from_mvar", "vm_from_pu"),
            ("trafo", net.trafo, net.res_trafo, "hv_bus", "p_hv_mw", "q_hv_mvar", "vm_hv_pu"),
        ):
            mon = tbl["hc_monitor"].fillna(True).astype(bool) if "hc_monitor" in tbl else None
            for i in tbl.index[tbl.in_service]:
                if mon is not None and not mon.at[i]:
                    continue
                ld = res.at[i, "loading_percent"]
                if not np.isfinite(ld):
                    continue
                if kind == "line":
                    srate = (math.sqrt(3) * float(net.bus.at[tbl.at[i, fb], "vn_kv"]) * float(tbl.at[i, "max_i_ka"])
                             * float(tbl.at[i, "df"]) * float(tbl.at[i, "parallel"]))
                else:
                    srate = float(tbl.at[i, "sn_mva"])
                scale, lim, _ = self._thermal_basis(tbl, i, contingency)
                vm = float(res.at[i, vcol]) or 1.0
                pos[(kind, int(i))] = len(P)
                P.append(float(res.at[i, pcol]) / vm)
                Q.append(float(res.at[i, qcol]) / vm)
                S.append(ld / 100.0 * srate)
                SL.append(srate * lim / (100.0 * scale))
                TL.append(srate * self.crit.preexisting_tol_pct / (100.0 * scale))
                if state == BASE:
                    self._mon.append((kind, int(i)))
        self._flows0[state] = {"pos": pos, "p": np.array(P), "q": np.array(Q), "s": np.array(S),
                               "slim": np.array(SL), "tol": np.array(TL)}

    def _new_violations(self, net, state) -> list:
        """Violations that are new, or pre-existing ones worsened beyond tolerance."""
        viols, emap = self._violation_map(net, state)
        ref = self.reference[state]
        out = []
        for key, v in viols:
            if key in self._ignore:
                continue
            exc = emap[key]
            if key not in ref:
                out.append(v)
                continue
            if self.crit.preexisting_policy == "ignore":
                continue
            tol = self.crit.preexisting_tol_pu if key[0] in ("vlow", "vhigh") else self.crit.preexisting_tol_pct
            if exc - ref[key] > tol:
                v.element += " (pre-existing, worsened)"
                out.append(v)
        return out

    # --------------------------------------------------------------- plant
    def _prepare(self, bus_idx):
        work = copy.deepcopy(self.base)
        use_gen = self.reactive == "voltage" and bus_idx not in self.vc_buses
        plant_gen = None
        if use_gen:
            plant_gen = pp.create_gen(work, bus_idx, p_mw=0.0, vm_pu=float(self.ref_vm.at[bus_idx]),
                                      name="HostCap plant", in_service=False)
        plant_sgen = pp.create_sgen(work, bus_idx, p_mw=0.0, q_mvar=0.0, name="HostCap plant (PQ)")
        return work, plant_gen, plant_sgen

    def _dispatch(self, work, p_mw: float) -> None:
        if self.redispatch == "proportional":
            work.gen.loc[self.gen_idx, "p_mw"] = proportional_reduction(self.p0, self.pmin, p_mw)

    def _solve_with_plant(self, work, plant_gen, plant_sgen, p_mw: float):
        """Solve load flow with the plant at p_mw. Returns (converged, q_mvar, q_limited)."""
        qmax = self.q_per_mw * p_mw
        if plant_gen is not None:
            work.gen.at[plant_gen, "in_service"] = True
            work.gen.at[plant_gen, "p_mw"] = p_mw
            work.gen.at[plant_gen, "min_q_mvar"] = -qmax
            work.gen.at[plant_gen, "max_q_mvar"] = qmax
            work.sgen.at[plant_sgen, "in_service"] = False
            if not self._runpp(work):
                return False, None, False
            q = float(work.res_gen.at[plant_gen, "q_mvar"])
            if abs(q) <= qmax + 1e-6:
                # With limits enforced, pandapower holds Q at the limit itself.
                at_limit = qmax > 1e-9 and abs(abs(q) - qmax) <= 1e-4 * max(1.0, qmax)
                return True, q, at_limit
            # Reactive limit reached: hold Q at the limit, bus voltage floats
            work.gen.at[plant_gen, "in_service"] = False
            q = math.copysign(qmax, q)
        else:
            q = 0.0
        work.sgen.at[plant_sgen, "in_service"] = True
        work.sgen.at[plant_sgen, "p_mw"] = p_mw
        work.sgen.at[plant_sgen, "q_mvar"] = q
        ok = self._runpp(work)
        return ok, (q if ok else None), plant_gen is not None

    def _check(self, work, pg, ps, p_mw: float, full: bool):
        """Evaluate base case and all N-1 outages at p_mw.

        Returns (feasible, violations, plant_q, q_limited) where plant_q is
        from the base case. With full=False, stops at the first failure.
        """
        self._dispatch(work, p_mw)
        found, q_base, qlim_base = [], None, False
        # Base case always first (it supplies the plant Q for the report).
        # Outages are checked most-recently-failed first: this only changes
        # speed, not the result, because every outage is checked before a
        # step is declared feasible.
        for state in [BASE] + self._order:
            self._apply_outage(work, state, out=True)
            ok, q, qlim = self._solve_with_plant(work, pg, ps, p_mw)
            if ok:
                new = self._new_violations(work, state)
            else:
                oid = self._oid(state)
                new = [Violation("non_convergence", "Load flow", self.state_name(state), math.nan, math.nan, math.inf, "", oid)]
            if state == BASE:
                q_base, qlim_base = q, qlim
            self._apply_outage(work, state, out=False)
            if new:
                found.extend(new)
                if state != BASE and self._order[0] != state:
                    self._order.remove(state)
                    self._order.insert(0, state)
                if not full:
                    break
        return (not found), found, q_base, qlim_base

    # --------------------------------------------------------------- search
    def screen_bus(self, label: str) -> BusResult:
        t0 = time.time()
        bus_idx = label_to_index(self.base, label)
        work, pg, ps = self._prepare(bus_idx)
        res = BusResult(bus=str(label), capability_mw=0.0, status="")
        if self.reactive == "voltage" and pg is None:
            res.warnings.append("Bus voltage is already controlled by an existing unit; plant modeled at unity power factor")

        hi_cap = min(self.pmax, self.headroom)
        ok_top, _, q_top, ql_top = self._check(work, pg, ps, hi_cap, full=False)
        if ok_top:
            res.capability_mw = hi_cap
            res.plant_q_mvar, res.plant_q_limited = q_top, ql_top
            if self.headroom < self.pmax:
                res.status = "Limited by redispatch headroom (no network limit found)"
            else:
                res.status = f"No limit found up to the search maximum ({self.pmax:g} MW)"
            res.runtime_s = time.time() - t0
            return res

        lo, hi = 0.0, hi_cap
        # Start near the linear estimate when there is one: two AC checks at
        # 90% and 110% of it usually bracket the answer, so fewer load flows
        # are needed. The AC checks alone decide the result.
        est = (self.linear.get(str(label)) or {}).get("est") if self.use_linear else None
        if est is not None and self.tol < 0.9 * est < hi:
            a = 0.9 * est
            if self._check(work, pg, ps, a, full=False)[0]:
                lo = a
                b = min(1.1 * est, hi)
                if b - lo > self.tol and b < hi:
                    if self._check(work, pg, ps, b, full=False)[0]:
                        lo = b
                    else:
                        hi = b
            else:
                hi = a
        while hi - lo > self.tol:
            mid = 0.5 * (lo + hi)
            if self._check(work, pg, ps, mid, full=False)[0]:
                lo = mid
            else:
                hi = mid

        # Bisection assumes violations only grow with output. Spot-check below.
        probes = [f * lo for f in (0.25, 0.5, 0.75) if f * lo > self.tol]
        bad = [p for p in probes if not self._check(work, pg, ps, p, full=False)[0]]
        if bad:
            res.warnings.append("Non-monotonic result: a violation appears at a lower output; rescanned from 0 MW")
            step = max(10 * self.tol, hi_cap / 50.0)
            p_ok, p_bad = 0.0, None
            p = step
            while p <= hi_cap + 1e-9:
                if self._check(work, pg, ps, p, full=False)[0]:
                    p_ok = p
                else:
                    p_bad = p
                    break
                p += step
            lo, hi = p_ok, (p_bad if p_bad is not None else hi_cap)
            while hi - lo > self.tol:
                mid = 0.5 * (lo + hi)
                if self._check(work, pg, ps, mid, full=False)[0]:
                    lo = mid
                else:
                    hi = mid

        res.capability_mw = math.floor(lo / self.tol) * self.tol
        _, q_res, ql_res = self._check(work, pg, ps, res.capability_mw, full=False)[1:]
        res.plant_q_mvar, res.plant_q_limited = q_res, ql_res
        _, viols, _, _ = self._check(work, pg, ps, hi, full=True)
        viols.sort(key=lambda v: v.severity, reverse=True)
        res.violations_at_limit = viols
        res.binding = viols[0] if viols else None
        res.status = "Network limit found"
        if res.capability_mw <= 0:
            res.status = "No capability: a limit is violated at the smallest step"
        if self.next_limit and res.binding is not None:
            self._next_limit(work, pg, ps, res, hi_cap)
        res.runtime_s = time.time() - t0
        return res

    def screen_linear(self, labels=None) -> list:
        """Linear (DC) thermal estimates only: fast, no AC search.

        For a first pass on large networks. Voltage limits are not checked
        and the values are estimates; confirm the promising buses with the
        full AC screen.
        """
        from . import linear
        if labels is None:
            labels = candidate_labels(self.base)
        labels = [str(x) for x in labels]
        for lbl in labels:
            label_to_index(self.base, lbl)
        self.linear.update(linear.build(self, labels)[0])
        out = []
        for lbl in labels:
            L = self.linear[lbl]
            r = BusResult(bus=lbl, capability_mw=math.floor(L["est"] / self.tol) * self.tol,
                          status="Linear estimate (thermal only, not AC-checked)")
            if L["bind"] is not None:
                (kind, i), state = L["bind"]
                tbl = self.base[kind]
                a, b = ("from_bus", "to_bus") if kind == "line" else ("hv_bus", "lv_bus")
                name = ("Line " if kind == "line" else "Transformer ") + f"{self._lbl(tbl.at[i, a])}-{self._lbl(tbl.at[i, b])} (#{i})"
                _, lim, rname = self._thermal_basis(tbl, i, state != BASE)
                r.binding = Violation(f"thermal_{kind}", name, self.state_name(state), math.nan, lim, 0.0,
                                      f"{kind}:{i}", self._oid(state), "", rname)
            else:
                r.status = "Linear estimate: no thermal limit found up to the search maximum"
            out.append(r)
        return out

    # ------------------------------------------------------------ clusters
    def _prepare_cluster(self, bus_idxs):
        work = copy.deepcopy(self.base)
        plants = []
        for b in bus_idxs:
            use_gen = self.reactive == "voltage" and b not in self.vc_buses
            g = pp.create_gen(work, b, p_mw=0.0, vm_pu=float(self.ref_vm.at[b]), name="HostCap plant",
                              in_service=False) if use_gen else None
            sg = pp.create_sgen(work, b, p_mw=0.0, q_mvar=0.0, name="HostCap plant (PQ)")
            plants.append((g, sg))
        return work, plants

    def _solve_cluster(self, work, plants, p_each) -> bool:
        """Solve with every cluster plant at its output. Each plant controls
        its bus voltage within the power factor limit (or runs at unity when
        its bus is already voltage-controlled), as a single plant does."""
        for (g, sg), p in zip(plants, p_each):
            qmax = self.q_per_mw * p
            if g is not None:
                work.gen.at[g, "in_service"] = True
                work.gen.at[g, "p_mw"] = p
                work.gen.at[g, "min_q_mvar"] = -qmax
                work.gen.at[g, "max_q_mvar"] = qmax
                work.sgen.at[sg, "in_service"] = False
            else:
                work.sgen.at[sg, "in_service"] = True
                work.sgen.at[sg, "p_mw"] = p
                work.sgen.at[sg, "q_mvar"] = 0.0
        if not self._runpp(work):
            return False
        if self.enforce_q:
            return True
        # Without enforced limits, a plant beyond its reactive limit is held
        # at the limit (as in the single-plant search) and solved again.
        for _ in range(len(plants)):
            moved = False
            for (g, sg), p in zip(plants, p_each):
                if g is None or not work.gen.at[g, "in_service"]:
                    continue
                qmax = self.q_per_mw * p
                q = float(work.res_gen.at[g, "q_mvar"])
                if abs(q) > qmax + 1e-6:
                    work.gen.at[g, "in_service"] = False
                    work.sgen.at[sg, "in_service"] = True
                    work.sgen.at[sg, "p_mw"] = p
                    work.sgen.at[sg, "q_mvar"] = math.copysign(qmax, q)
                    moved = True
            if not moved:
                return True
            if not self._runpp(work):
                return False
        return True

    def _check_cluster(self, work, plants, p_each, full: bool):
        total = float(sum(p_each))
        self._dispatch(work, total)
        found = []
        for state in [BASE] + self._order:
            self._apply_outage(work, state, out=True)
            ok = self._solve_cluster(work, plants, p_each)
            if ok:
                new = self._new_violations(work, state)
            else:
                new = [Violation("non_convergence", "Load flow", self.state_name(state), math.nan, math.nan, math.inf,
                                 "", self._oid(state))]
            self._apply_outage(work, state, out=False)
            if new:
                found.extend(new)
                if not full:
                    break
        return (not found), found

    def screen_cluster(self, name: str, plants: dict) -> ClusterResult:
        """Screen plants at several buses together.

        1. Pass/fail: all plants at their requested MW at once, base case and
           every outage, with the same criteria as a single plant.
        2. Largest total: all plants grown together at the requested size
           ratio until the first limit (search on the common scale factor).
        """
        t0 = time.time()
        labels = [str(k) for k in plants]
        req = np.array([float(plants[k]) for k in plants])
        if len(labels) < 2:
            raise ValueError(f"Cluster {name}: a cluster needs at least two plants")
        if len(set(labels)) != len(labels):
            raise ValueError(f"Cluster {name}: a bus appears twice")
        if (req <= 0).any():
            raise ValueError(f"Cluster {name}: every plant needs a size above 0 MW")
        idxs = [label_to_index(self.base, lbl) for lbl in labels]
        R = float(req.sum())
        res = ClusterResult(name=name, plants={k: float(v) for k, v in zip(labels, req)}, requested_mw=R)
        work, pl = self._prepare_cluster(idxs)
        hi_cap = min(self.pmax, self.headroom)
        if R > self.headroom + 1e-6:
            res.warnings.append(f"Requested total {R:g} MW exceeds the redispatch headroom ({self.headroom:.0f} MW)")
        else:
            res.fits, res.violations_at_request = self._check_cluster(work, pl, req, full=True)
            res.violations_at_request.sort(key=lambda v: v.severity, reverse=True)

        # search on the scale factor f (total = f * R)
        f_hi = hi_cap / R
        tolf = self.tol / R
        if self._check_cluster(work, pl, req * f_hi, full=False)[0]:
            lo, hi = f_hi, None
        else:
            lo, hi = 0.0, f_hi
            if res.fits and 1.0 < f_hi:
                lo = 1.0
            elif not res.fits and R <= self.headroom + 1e-6:
                hi = min(hi, 1.0)
            while hi - lo > tolf:
                mid = 0.5 * (lo + hi)
                if self._check_cluster(work, pl, req * mid, full=False)[0]:
                    lo = mid
                else:
                    hi = mid
            probes = [x * lo for x in (0.25, 0.5, 0.75) if x * lo * R > self.tol]
            if any(not self._check_cluster(work, pl, req * p, full=False)[0] for p in probes):
                res.warnings.append("Non-monotonic result: a violation appears at a lower total; review in a detailed study")
        total = math.floor(lo * R / self.tol) * self.tol
        res.capability_mw = total
        res.shares = {k: float(v) for k, v in zip(labels, req * (total / R))}
        if hi is None:
            res.status = ("No limit found up to the redispatch headroom" if self.headroom < self.pmax
                          else f"No limit found up to the search maximum ({self.pmax:g} MW)")
        else:
            viols = self._check_cluster(work, pl, req * hi, full=True)[1]
            viols.sort(key=lambda v: v.severity, reverse=True)
            res.binding = viols[0] if viols else None
            res.status = "Network limit found" if total > 0 else "No capability: a limit is violated at the smallest step"

        # branches the plants load in the same direction (linear factors)
        try:
            from .linear import LinearModel
            lm = LinearModel(self, idxs)
            state = BASE
            if res.binding is not None and res.binding.outage_id:
                state = next((c for c in self.contingencies if self._oid(c) == res.binding.outage_id), BASE)
            if state != BASE and state[0] == "trafo3w":
                rows_out = [lm.row[("trafo", int(i))] for i in self.t3w[state[1]] if ("trafo", int(i)) in lm.row]
            else:
                rows_out = lm.outage_rows(state) if state != BASE else []
            D = lm.post_outage(rows_out)
            if D is not None:
                cand = []
                for key in self._mon:
                    r = lm.row.get(key)
                    if r is None:
                        continue
                    f = D[r, :]
                    if (np.abs(f) >= 0.05).all() and (np.sign(f) == np.sign(f[0])).all():
                        cand.append((float(np.abs(f).sum()), key, f))
                cand.sort(key=lambda x: -x[0])
                bkey = res.binding.element_id if res.binding is not None else ""
                for _, (kind, i), f in cand[:6]:
                    res.shared.append({"el": self._elname(kind, i), "id": f"{kind}:{i}", "binding": f"{kind}:{i}" == bkey,
                                       "cond": self.state_name(state),
                                       "factors": {lbl: float(x) for lbl, x in zip(labels, f)}})
        except Exception as err:  # the factors are context only; never fail the screen on them
            res.warnings.append(f"Shared-branch factors not available ({err})")
        res.runtime_s = time.time() - t0
        return res

    def _elname(self, kind, i) -> str:
        tbl = self.base[kind]
        a, b = ("from_bus", "to_bus") if kind == "line" else ("hv_bus", "lv_bus")
        return ("Line " if kind == "line" else "Transformer ") + f"{self._lbl(tbl.at[i, a])}-{self._lbl(tbl.at[i, b])} (#{i})"

    def _next_limit(self, work, pg, ps, res, hi_cap) -> None:
        """Capability if the binding branch were upgraded (its limit ignored).

        Only branch (line or transformer) overloads can be upgraded this way.
        Voltage limits call for reactive support instead, so none is computed.
        """
        b = res.binding
        if not b.kind.startswith("thermal"):
            res.next_note = ("Voltage-limited: reactive support or voltage control is needed, not a branch upgrade"
                             if b.kind.startswith("voltage") else "Not available for this limit type")
            return
        kind, idx = b.element_id.split(":")
        self._ignore = {(kind, int(idx))}
        try:
            lo = res.capability_mw
            ok, _, _, _ = self._check(work, pg, ps, hi_cap, full=False)
            if ok:
                res.next_mw = hi_cap
                res.next_note = ("No further limit up to the redispatch headroom" if self.headroom < self.pmax
                                 else f"No further limit up to the search maximum ({self.pmax:g} MW)")
                return
            hi = hi_cap
            while hi - lo > self.tol:
                mid = 0.5 * (lo + hi)
                if self._check(work, pg, ps, mid, full=False)[0]:
                    lo = mid
                else:
                    hi = mid
            res.next_mw = math.floor(lo / self.tol) * self.tol
            viols = self._check(work, pg, ps, hi, full=True)[1]
            viols.sort(key=lambda v: v.severity, reverse=True)
            res.next_binding = viols[0] if viols else None
        finally:
            self._ignore = set()

    def screen(self, labels=None, progress=None, workers: int = 1) -> list:
        """Screen several buses. Results are returned in the order requested."""
        if labels is None:
            labels = candidate_labels(self.base)
        labels = [str(x) for x in labels]
        for lbl in labels:              # fail early on a bad label
            label_to_index(self.base, lbl)
        if self.use_linear:
            # Optional: the linear model only speeds up the search and adds the
            # sensitivities. If it cannot be built for this network, the AC
            # screen runs without it.
            from . import linear
            try:
                self.linear.update(linear.build(self, labels)[0])
            except Exception as err:
                self.linear = {}
                self.linear_note = f"Linear factors not available for this network ({type(err).__name__}: {err})"
                print(f"  note: {self.linear_note}; screening without them", flush=True)
                notes = list(self.base["hostcap_notes"]) if "hostcap_notes" in self.base else []
                self.base["hostcap_notes"] = notes + [self.linear_note + "; the AC screen ran without them."]
        if workers <= 1:
            out = []
            for n, lbl in enumerate(labels, 1):
                out.append(self.screen_bus(lbl))
                if progress:
                    progress(n, len(labels), out[-1])
            return out

        from concurrent.futures import ProcessPoolExecutor, as_completed
        results = {}
        with ProcessPoolExecutor(max_workers=workers, initializer=_init_worker, initargs=(self,)) as pool:
            futs = {pool.submit(_worker_screen, lbl): lbl for lbl in labels}
            for n, fut in enumerate(as_completed(futs), 1):
                r = fut.result()
                results[r.bus] = r
                if progress:
                    progress(n, len(labels), r)
        return [results[lbl] for lbl in labels]


_WORKER = None


def _init_worker(screener):
    global _WORKER
    _WORKER = screener


def _worker_screen(label):
    return _WORKER.screen_bus(label)
