"""Read PSS/E .raw (versions 32, 33 and 35) and .dyr files into a pandapower network.

Shared with LargeLoad-Screen (same author, same license).

How the import works
--------------------
1. PowSyBl (the ``pypowsybl`` package) parses the .raw file. It handles the
   PSS/E record formats, three-winding transformers and switched shunts.
2. This module converts PowSyBl's network tables into a pandapower network.
   (pandapower's own PowSyBl converter was tested and gave wrong regulated
   voltages and failed on zero-impedance transformer windings, so it is not
   used.)
3. Data that PowSyBl does not keep, but short-circuit screening needs, is read
   straight from the .raw generator records: machine base MBASE and the source
   impedance ZR + jZX (on MBASE), plus the machine control mode WMOD when present.
4. An optional .dyr file supplies the sub-transient reactance X''d of GENROU and
   GENSAL machines, and identifies inverter-based resources (IBRs) by their
   dynamic model, so they are not counted as short-circuit sources.
5. ``compare_power_flow`` re-solves the converted network with pandapower and
   compares every bus voltage with PowSyBl's own solution of the .raw file. A
   close match shows the conversion is faithful.

Per-unit conventions used below
-------------------------------
PowSyBl stores a two-winding transformer as an ideal transformer at side 1
(V2 = rho * V1, where rho already includes the rated ratio) followed by the
series impedance on side 2, in ohms. pandapower places the ideal transformer at
its high-voltage (HV) bus and the impedance on its low-voltage (LV) side,
referred to vn_lv_kv. The conversion keeps the series impedance on the same
physical side, so the model is exact for any tap position.
"""

from __future__ import annotations

import contextlib
import copy
import logging
import os
import sys
import math
import re
import warnings
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from .errors import InputError

S_BASE_MVA = 100.0
#: Branch impedance (pu on 100 MVA) below which a line or winding is treated as
#: a zero-impedance connection. 0.0001 pu is the PSS/E default threshold (THRSHZ).
ZERO_Z_PU = 1e-4

#: PSS/E dynamic models of inverter-based resources and other converters. A
#: machine with one of these models contributes no short-circuit current in
#: the classical method (screening convention, see the documentation).
IBR_DYR_MODELS = {
    "REGCA1", "REGCAU1", "REGC_A", "REGCBU1", "REGC_B", "REGCCU1", "REGC_C",
    "REECA1", "REECAU1", "REEC_A", "REECBU1", "REEC_B", "REECCU1", "REEC_C", "REEC_D", "REEC_E",
    "REPCAU1", "REPCA1", "REPC_A", "REPC_B", "REPC_C", "WT3G1", "WT3G2", "WT4G1", "WT4G2",
    "WT3E1", "WT4E1", "PVGU1", "PVEU1", "PVD1", "DERA", "DER_A", "GFM_A", "GFM_B", "GFM_C",
    "SVSMO1", "SVSMO2", "SVSMO3", "CSTATT", "CSVGN1", "CSVGN5", "CSTCNT",
}

#: .dyr synchronous-machine models whose X''d this module reads, and the
#: position of X''d among the model's parameters (after BUS, 'MODEL', ID).
#: Orders follow the PSS/E model definitions; they match the parameter lists
#: in ANDES's PSS/E .dyr mapping (andes/io/psse-dyr.yaml), which the tests check.
#:   GENROU: T'do T''do T'qo T''qo H D Xd Xq X'd X'q X''d Xl S(1.0) S(1.2)
#:   GENSAL: T'do T''do T''qo H D Xd Xq X'd X''d Xl S(1.0) S(1.2) Xtran
XDSS_POSITION = {"GENROU": 10, "GENSAL": 8}
#: Classical machine: no X''d in the .dyr record; the .raw source impedance ZX is used.
CLASSICAL_MODELS = {"GENCLS"}


# ---------------------------------------------------------------------------
# Low-level .raw / .dyr text parsing
# ---------------------------------------------------------------------------

_TOKEN = re.compile(r"'[^']*'|\"[^\"]*\"|[^,\s]+")


def _tokens(line: str) -> list[str]:
    """Split one PSS/E record into fields: commas or blanks separate fields,
    quoted strings stay whole, and a '/' outside quotes starts a comment."""
    out = []
    for m in _TOKEN.finditer(line):
        tok = m.group(0)
        if tok.startswith("/"):
            break
        if "/" in tok and tok[0] not in "'\"":
            out.append(tok.split("/", 1)[0])
            break
        out.append(tok)
    return [t for t in out if t != ""]


def _unquote(tok: str) -> str:
    return tok.strip("'\"").strip()


def _is_end(tokens: list[str]) -> bool:
    return len(tokens) > 0 and tokens[0] in ("0", "Q", "q")


@dataclass
class RawMachine:
    """Short-circuit data for one generator record of a .raw file."""

    bus: int
    gid: str
    mbase: float
    zr: float
    zx: float
    status: int
    wmod: int | None


def read_raw_machines(path: str | Path) -> tuple[int, float, list[RawMachine]]:
    """Return (revision, system base MVA, generator records) from a .raw file.

    Only the case identification and generator sections are read here; the
    rest of the file is parsed by PowSyBl.
    """
    lines = Path(path).read_text(errors="replace").splitlines()
    lines = [ln for ln in lines if not ln.lstrip().startswith("@!")]
    if not lines:
        raise InputError(f"{path}: the file is empty.")
    head = _tokens(lines[0])
    try:
        sbase = float(head[1]) if len(head) > 1 else S_BASE_MVA
        rev = int(float(head[2])) if len(head) > 2 else 33
    except ValueError:
        raise InputError(f"{path}: the first line is not a PSS/E case identification record.") from None
    if rev not in (32, 33, 34, 35, 36):
        raise InputError(f"{path}: PSS/E revision {rev} is not supported (32 to 35 are tested).")

    body = lines[3:]
    i = 0
    # Version 35 and later may start with system-wide data (GENERAL, GAUSS, ...).
    first = next((ln for ln in body if ln.strip()), "")
    if rev >= 35 and (first.strip()[:1].isalpha() or "SYSTEM-WIDE" in first.upper()
                      or _starts_system_wide(body)):
        while i < len(body) and not _is_end(_tokens(body[i])):
            i += 1
        i += 1  # skip the end-of-system-wide-data record

    # Sections in order: bus, load, fixed shunt, generator.
    for _ in range(3):
        while i < len(body) and not _is_end(_tokens(body[i])):
            i += 1
        i += 1
    machines = []
    k_mbase = 9 if rev >= 35 else 8   # version 35 adds NREG after IREG
    # WMOD follows PB (v33) or BASLOD (v35) and four owner/fraction pairs; it is
    # read only when the record is written out that far.
    k_wmod = k_mbase + (19 if rev >= 35 else 18)
    while i < len(body):
        t = _tokens(body[i])
        i += 1
        if not t:
            continue
        if _is_end(t):
            break
        if len(t) < k_mbase + 3:
            raise InputError(f"{path}: a generator record is too short to read: {body[i - 1].strip()!r}")
        try:
            status_pos = k_mbase + 6
            machines.append(RawMachine(
                bus=int(float(t[0])), gid=_unquote(t[1]), mbase=float(t[k_mbase]),
                zr=float(t[k_mbase + 1]), zx=float(t[k_mbase + 2]),
                status=int(float(t[status_pos])) if len(t) > status_pos else 1,
                wmod=int(float(t[k_wmod])) if len(t) > k_wmod else None,
            ))
        except ValueError:
            raise InputError(f"{path}: could not read generator record {body[i - 1].strip()!r}") from None
    return rev, sbase, machines


def read_raw_ratings(path: str | Path) -> dict[str, tuple[float, float, float]]:
    """Thermal ratings (MVA) of every branch and transformer winding.

    PowSyBl keeps only RATEA (as the permanent current limit), so RATEB and
    RATEC are read here straight from the branch and transformer records.
    Keys match PowSyBl's element ids without the prefix and padding:
      "L:<i>-<j>-<ckt>"            line
      "T:<i>-<j>-<ckt>"            two-winding transformer
      "T:<i>-<j>-<k>-<ckt>:<w>"    three-winding transformer, winding w (1 to 3)
    Values are (RATEA, RATEB, RATEC); in versions 34 and later these are
    RATE1, RATE2 and RATE3. Missing fields read as 0 (no rating).
    """
    lines = Path(path).read_text(errors="replace").splitlines()
    lines = [ln for ln in lines if not ln.lstrip().startswith("@!")]
    head = _tokens(lines[0]) if lines else []
    rev = int(float(head[2])) if len(head) > 2 else 33
    body = lines[3:]
    i = 0
    first = next((ln for ln in body if ln.strip()), "")
    if rev >= 35 and (first.strip()[:1].isalpha() or "SYSTEM-WIDE" in first.upper() or _starts_system_wide(body)):
        while i < len(body) and not _is_end(_tokens(body[i])):
            i += 1
        i += 1

    def skip_section():
        nonlocal i
        while i < len(body) and not _is_end(_tokens(body[i])):
            i += 1
        i += 1

    def rates(t, k):
        out = []
        for n in range(3):
            try:
                out.append(float(t[k + n]) if len(t) > k + n else 0.0)
            except ValueError:
                out.append(0.0)
        return tuple(out)

    def ckt(tok):
        return _unquote(tok)

    for _ in range(4):                      # bus, load, fixed shunt, generator
        skip_section()
    out: dict[str, tuple[float, float, float]] = {}
    k_rate = 7 if rev >= 34 else 6          # version 34 adds NAME before RATE1
    while i < len(body):                    # branch data
        t = _tokens(body[i])
        i += 1
        if not t:
            continue
        if _is_end(t):
            break
        try:
            a, b = abs(int(float(t[0]))), abs(int(float(t[1])))
        except (ValueError, IndexError):
            continue
        out[f"L:{a}-{b}-{ckt(t[2])}"] = rates(t, k_rate)
    if rev >= 34:                           # system switching device data
        skip_section()
    while i < len(body):                    # transformer data: 4 records (two-winding) or 5 (three-winding)
        t = _tokens(body[i])
        if not t:
            i += 1
            continue
        if _is_end(t):
            break
        try:
            a, b, k = abs(int(float(t[0]))), abs(int(float(t[1]))), abs(int(float(t[2])))
        except (ValueError, IndexError):
            break
        c = ckt(t[3])
        if k == 0:
            out[f"T:{a}-{b}-{c}"] = rates(_tokens(body[i + 2]), 3) if i + 2 < len(body) else (0.0, 0.0, 0.0)
            i += 4
        else:
            for w in range(1, 4):
                rec = _tokens(body[i + 1 + w]) if i + 1 + w < len(body) else []
                out[f"T:{a}-{b}-{k}-{c}:{w}"] = rates(rec, 3)
            i += 5
    return out


def _starts_system_wide(body: list[str]) -> bool:
    for ln in body[:5]:
        if "END OF SYSTEM-WIDE DATA" in ln.upper():
            return True
    return False


@dataclass
class DyrData:
    """What the screening needs from a .dyr file."""

    xdss: dict[tuple[int, str], tuple[str, float]] = field(default_factory=dict)  # (bus, id) -> (model, X''d on MBASE)
    classical: set[tuple[int, str]] = field(default_factory=set)
    ibr: dict[tuple[int, str], str] = field(default_factory=dict)  # (bus, id) -> model name
    other_machine_models: dict[str, int] = field(default_factory=dict)


def read_dyr(path: str | Path) -> DyrData:
    """Read sub-transient reactances and IBR models from a PSS/E .dyr file.

    Records end with '/', and may span several lines.
    """
    text = Path(path).read_text(errors="replace")
    out = DyrData()
    buf: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("//") or line.startswith("@!"):
            continue
        done = "/" in _strip_quoted(line)
        part = line.split("/", 1)[0] if done else line
        buf.extend(_TOKEN.findall(part))
        if done:
            _store_dyr_record(buf, out, path)
            buf = []
    return out


def _strip_quoted(s: str) -> str:
    return re.sub(r"'[^']*'|\"[^\"]*\"", "", s)


def _store_dyr_record(tok: list[str], out: DyrData, path) -> None:
    if len(tok) < 3:
        return
    try:
        bus = int(float(tok[0]))
    except ValueError:
        return
    model = _unquote(tok[1]).upper()
    gid = _unquote(tok[2])
    params = tok[3:]
    key = (bus, gid)
    if model in XDSS_POSITION:
        pos = XDSS_POSITION[model]
        if len(params) <= pos:
            raise InputError(f"{path}: {model} record for bus {bus} id {gid!r} has too few parameters.")
        out.xdss[key] = (model, float(params[pos]))
    elif model in CLASSICAL_MODELS:
        out.classical.add(key)
    elif model in IBR_DYR_MODELS:
        out.ibr[key] = model
    elif model.startswith("GEN"):
        out.other_machine_models[model] = out.other_machine_models.get(model, 0) + 1


# ---------------------------------------------------------------------------
# PowSyBl network -> pandapower network
# ---------------------------------------------------------------------------

@dataclass
class ImportReport:
    """What happened during a .raw import, for the readiness check."""

    revision: int
    counts: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    unsupported: dict[str, int] = field(default_factory=dict)
    source_data: dict[str, int] = field(default_factory=dict)  # where X''d came from


@contextlib.contextmanager
def _quiet_native():
    """Silence start-up notices printed below Python (PowSyBl's Java engine
    writes to the process's standard error). Python exceptions still propagate."""
    try:
        fd = sys.stderr.fileno()
    except (AttributeError, OSError, ValueError):  # no real stderr (some IDEs)
        yield
        return
    sys.stderr.flush()
    saved = os.dup(fd)
    try:
        with open(os.devnull, "w") as null:
            os.dup2(null.fileno(), fd)
            yield
    finally:
        sys.stderr.flush()
        os.dup2(saved, fd)
        os.close(saved)


def generators_table(ps) -> pd.DataFrame:
    """PowSyBl generator table with stable column names across pypowsybl versions.

    Adds 'hc_voltage_control' (bool) and 'hc_target_q' (Mvar). Newer pypowsybl
    deprecates voltage_regulator_on / target_q in favor of regulating +
    regulation_mode / local_target_q; both forms are read here, quietly.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        warnings.simplefilter("ignore", FutureWarning)
        g = ps.get_generators(all_attributes=True)
    if "regulating" in g.columns and "regulation_mode" in g.columns:
        g["hc_voltage_control"] = g["regulating"].astype(bool) & (g["regulation_mode"].astype(str) == "VOLTAGE")
    else:
        g["hc_voltage_control"] = g["voltage_regulator_on"].astype(bool)
    g["hc_target_q"] = g["local_target_q"] if "local_target_q" in g.columns else g["target_q"]
    return g


def loading_limits(ps) -> pd.DataFrame:
    """Branch current limits (get_loading_limits; get_operational_limits on older pypowsybl)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        getter = getattr(ps, "get_loading_limits", None) or ps.get_operational_limits
        return getter().reset_index()


def _pypowsybl():
    logging.getLogger("powsybl").setLevel(logging.ERROR)   # before import: hides the 'opf' notice
    try:
        with _quiet_native():
            import pypowsybl.network as pn  # noqa: F401
            import pypowsybl.loadflow as lf  # noqa: F401
    except ImportError:  # pragma: no cover - depends on the user's install
        raise InputError("Reading PSS/E .raw files needs the 'pypowsybl' package: "
                         "pip install \"hostcap-screen[psse]\"") from None
    return pn, lf


def load_raw(path: str | Path, dyr: str | Path | None = None, default_xdss: float = 0.20):
    """Convert a PSS/E .raw file (plus optional .dyr) into a pandapower network.

    Returns (net, report, powsybl_network). Bus names in the pandapower network
    are the PSS/E bus numbers.
    """
    import pandapower as pp

    path = Path(path)
    if not path.exists():
        raise InputError(f"File not found: {path}")
    pn, _ = _pypowsybl()
    rev, sbase, machines = read_raw_machines(path)
    report = ImportReport(revision=rev)
    if abs(sbase - S_BASE_MVA) > 1e-9:
        report.notes.append(f"The case's system base is {sbase:g} MVA; results are reported in MVA and "
                            f"per-unit values on a {S_BASE_MVA:g} MVA base.")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        logging.getLogger("powsybl").setLevel(logging.ERROR)
        try:
            with _quiet_native():
                ps = pn.load(str(path))
        except Exception as err:  # PowSyBl raises its own exception types
            raise InputError(f"PowSyBl could not read {path.name}: {err}") from None

    net = pp.create_empty_network(sn_mva=S_BASE_MVA)
    net.f_hz = _frequency(path)
    vls = ps.get_voltage_levels()
    bb = ps.get_bus_breaker_view_buses()
    bus_of: dict[str, int] = {}
    for bid, row in bb.iterrows():
        vn = float(vls.at[row["voltage_level_id"], "nominal_v"])
        num = _bus_number(bid)
        idx = pp.create_bus(net, vn_kv=vn, name=num if num is not None else bid)
        bus_of[bid] = idx
    report.counts["buses"] = len(bb)

    def b(x) -> int | None:
        return bus_of.get(x) if isinstance(x, str) and x else None

    # --- lines ---------------------------------------------------------------
    n_jump = n_pu = n_asym = 0
    lines = ps.get_lines(all_attributes=True)
    for lid, ln in lines.iterrows():
        f, t = b(ln["bus_breaker_bus1_id"]), b(ln["bus_breaker_bus2_id"])
        if f is None or t is None or not (ln["connected1"] and ln["connected2"]):
            continue
        vf, vt = net.bus.at[f, "vn_kv"], net.bus.at[t, "vn_kv"]
        z_pu = abs(complex(ln["r"], ln["x"])) * S_BASE_MVA / (vf * vt)
        if z_pu < ZERO_Z_PU:
            pp.create_switch(net, f, t, et="b", closed=True, name=f"zero-impedance line {lid.strip()}")
            n_jump += 1
            continue
        if abs(vf - vt) > 1e-6 * max(vf, vt):
            # Line between buses of different nominal voltage (a per-unit branch in PSS/E).
            # PowSyBl stores it in ohms and siemens with unequal end shunts; convert the
            # two-port back to per unit on each bus's own voltage base.
            _add_pu_branch(net, f, t, complex(ln["r"], ln["x"]), complex(ln["g1"], ln["b1"]),
                           complex(ln["g2"], ln["b2"]), f"line {lid.strip()}")
            n_pu += 1
            continue
        y1, y2 = complex(ln["g1"], ln["b1"]), complex(ln["g2"], ln["b2"])
        symmetric = abs(y1 - y2) <= 1e-9 + 1e-6 * max(abs(y1), abs(y2))
        y_line = (y1 + y2) if symmetric else 0j
        pp.create_line_from_parameters(
            net, f, t, length_km=1.0, r_ohm_per_km=float(ln["r"]), x_ohm_per_km=float(ln["x"]),
            c_nf_per_km=y_line.imag / (2 * math.pi * net.f_hz) * 1e9, g_us_per_km=y_line.real * 1e6,
            max_i_ka=99.0, name=f"line {lid.strip()}")
        if not symmetric:
            # Unequal end admittances (PSS/E line shunts GI+jBI, GJ+jBJ): model each end as a shunt.
            for bus, y in ((f, y1), (t, y2)):
                vn = net.bus.at[bus, "vn_kv"]
                pp.create_shunt(net, bus, q_mvar=-y.imag * vn**2, p_mw=y.real * vn**2, vn_kv=vn,
                                name=f"line {lid.strip()} end shunt")
            n_asym += 1
    report.counts["lines"] = len(net.line) + len(net.impedance)
    if n_asym:
        report.notes.append(f"{n_asym} line(s) have unequal end admittances (line shunts); modeled as end shunts.")
    if n_pu:
        report.notes.append(f"{n_pu} line(s) join buses of different nominal voltage; each was converted to a "
                            "per-unit series impedance plus end shunts.")
    if n_jump:
        report.notes.append(f"{n_jump} zero-impedance line(s) (|Z| < {ZERO_Z_PU} pu) were modeled as closed "
                            "bus-tie switches.")

    # --- two-winding transformers -----------------------------------------
    t2 = ps.get_2_windings_transformers(all_attributes=True)
    n_tiny = 0
    for tid, tr in t2.iterrows():
        f, t = b(tr["bus_breaker_bus1_id"]), b(tr["bus_breaker_bus2_id"])
        if f is None or t is None or not (tr["connected1"] and tr["connected2"]):
            continue
        n_tiny += _add_trafo(net, f, t, r_ohm=tr["r_at_current_tap"], x_ohm=tr["x_at_current_tap"],
                             g_s=tr["g_at_current_tap"], b_s=tr["b_at_current_tap"],
                             u2=float(tr["rated_u2"]), rho=float(tr["rho"]), alpha=float(tr["alpha"]),
                             name=f"transformer {tid.strip()}")
    # --- three-winding transformers: star (T) model, one 2W per winding -----
    t3 = ps.get_3_windings_transformers(all_attributes=True)
    for tid, tr in t3.iterrows():
        u0 = float(tr["rated_u0"])
        star = pp.create_bus(net, vn_kv=u0, name=f"star {tid.strip()}")
        for k in (1, 2, 3):
            leg_bus = b(tr[f"bus_breaker_bus{k}_id"])
            if leg_bus is None or not tr[f"connected{k}"]:
                continue
            n_tiny += _add_trafo(net, leg_bus, star, r_ohm=tr[f"r{k}_at_current_tap"],
                                 x_ohm=tr[f"x{k}_at_current_tap"], g_s=tr[f"g{k}_at_current_tap"],
                                 b_s=tr[f"b{k}_at_current_tap"], u2=u0, rho=float(tr[f"rho{k}"]),
                                 alpha=float(tr[f"alpha{k}"]), name=f"transformer {tid.strip()} winding {k}")
    report.counts["transformers"] = len(t2) + len(t3)
    if len(t3):
        report.notes.append(f"{len(t3)} three-winding transformer(s) modeled as three windings joined at a star bus.")
    if n_tiny:
        report.notes.append(f"{n_tiny} transformer winding(s) with |Z| below {ZERO_Z_PU} pu were given "
                            f"{ZERO_Z_PU} pu (the PSS/E zero-impedance threshold).")

    # --- loads (constant power at the solved operating point) ---------------
    for lid, ld in ps.get_loads(all_attributes=True).iterrows():
        bb_id = b(ld["bus_breaker_bus_id"])
        if bb_id is None or not ld["connected"]:
            continue
        pp.create_load(net, bb_id, p_mw=float(ld["p0"]), q_mvar=float(ld["q0"]), name=f"load {lid.strip()}")
    report.counts["loads"] = len(net.load)

    # --- shunts (fixed admittance at the present switched step) ------------
    for sid, sh in ps.get_shunt_compensators(all_attributes=True).iterrows():
        bb_id = b(sh["bus_breaker_bus_id"])
        if bb_id is None or not sh["connected"]:
            continue
        vn = net.bus.at[bb_id, "vn_kv"]
        pp.create_shunt(net, bb_id, q_mvar=-float(sh["b"]) * vn**2, p_mw=float(sh["g"]) * vn**2,
                        vn_kv=vn, name=f"shunt {sid.strip()}")
    report.counts["shunts"] = len(net.shunt)

    # --- generators ----------------------------------------------------------
    dyr_data = read_dyr(dyr) if dyr else None
    raw_by_key = {(m.bus, m.gid): m for m in machines}
    slack_buses = set()  # bus-view ids of the case's slack (PSS/E type-3) bus
    try:
        slack_buses = set(ps.get_extensions("slackTerminal")["bus_id"].astype(str))
    except Exception:  # extension missing in some cases
        pass
    gens = generators_table(ps)
    slack_candidates: list[int] = []
    src_count = {"dyr X''d": 0, "raw ZX": 0, "assumed": 0, "not a source (IBR)": 0}
    for gid_full, g in gens.iterrows():
        bb_id = b(g["bus_breaker_bus_id"])
        if bb_id is None or not g["connected"]:
            continue
        busnum, mid = _gen_key(gid_full)
        raw = raw_by_key.get((busnum, mid))
        mbase = raw.mbase if raw and raw.mbase > 0 else float("nan")
        model, is_src, xdss, rdss_pu = _machine_short_circuit(raw, dyr_data, (busnum, mid), default_xdss)
        src_count[model] += 1
        sn = mbase if math.isfinite(mbase) else max(abs(float(g["max_p"])), abs(float(g["target_p"])), 1.0) / 0.85
        vn = net.bus.at[bb_id, "vn_kv"]
        common = dict(p_mw=float(g["target_p"]), name=f"gen {gid_full.strip()}", sn_mva=sn)
        if bool(g["hc_voltage_control"]):
            vm = float(g["local_target_v"]) / vn
            idx = pp.create_gen(net, bb_id, vm_pu=vm, min_q_mvar=float(g["min_q"]), max_q_mvar=float(g["max_q"]),
                                slack=False, **common)
            if str(g["bus_id"]) in slack_buses:
                slack_candidates.append(idx)
            table = "gen"
        else:
            idx = pp.create_sgen(net, bb_id, q_mvar=float(g["hc_target_q"]), **common)
            table = "sgen"
        net[table].loc[idx, "fault_source"] = bool(is_src)
        net[table].loc[idx, "xdss_pu"] = xdss if is_src else np.nan
        net[table].loc[idx, "rdss_ohm"] = rdss_pu * vn**2 / sn if is_src and math.isfinite(rdss_pu) else 0.0
        net[table].loc[idx, "xdss_source"] = model
    report.source_data = {k: v for k, v in src_count.items() if v}
    if src_count["assumed"]:
        report.notes.append(f"{src_count['assumed']} machine(s) had no usable sub-transient data; "
                            f"X''d = {default_xdss} pu on the machine base was ASSUMED.")
    if dyr_data and dyr_data.other_machine_models:
        names = ", ".join(f"{k} ({v})" for k, v in sorted(dyr_data.other_machine_models.items()))
        report.notes.append(f"Machine models not read for X''d (the .raw ZX was used instead): {names}.")
    if slack_candidates:
        net.gen.loc[max(slack_candidates, key=lambda i: net.gen.at[i, "sn_mva"]), "slack"] = True
    if not len(net.gen) or not net.gen["slack"].any():
        if len(net.gen):
            big = net.gen["sn_mva"].idxmax()
            net.gen.loc[big, "slack"] = True
            report.notes.append(f"No slack generator was marked; the largest machine ({net.gen.at[big, 'name']}) "
                                "was used as the power-flow slack.")
        else:
            raise InputError(f"{path.name}: no in-service voltage-controlling generator to use as the slack.")
    report.counts["generators"] = len(net.gen) + len(net.sgen)

    # --- elements not converted ------------------------------------------------
    for label, getter in (("HVDC lines", "get_hvdc_lines"), ("VSC converter stations", "get_vsc_converter_stations"),
                          ("LCC converter stations", "get_lcc_converter_stations"),
                          ("static var compensators", "get_static_var_compensators"),
                          ("dangling lines", "get_dangling_lines"), ("batteries", "get_batteries")):
        try:
            n = len(getattr(ps, getter)())
        except Exception:
            n = 0
        if n:
            report.unsupported[label] = n
    try:
        sw = ps.get_switches()
        if len(sw):
            for _, s in sw.iterrows():
                f, t = b(s.get("bus_breaker_bus1_id", "")), b(s.get("bus_breaker_bus2_id", ""))
                if f is not None and t is not None and not bool(s["open"]):
                    pp.create_switch(net, f, t, et="b", closed=True, name="switching device")
            report.notes.append(f"{len(sw)} switching device(s) read; closed ones join their buses.")
    except Exception:
        pass
    if report.unsupported:
        report.notes.append("NOT converted: " + ", ".join(f"{v} {k}" for k, v in report.unsupported.items())
                            + ". Check the power-flow comparison before trusting results.")
    return net, report, ps


def _add_pu_branch(net, f: int, t: int, z_ohm: complex, y1_s: complex, y2_s: complex, name: str) -> None:
    """Add a pi branch given in physical units between buses of different nominal voltage.

    The physical admittance matrix is converted to per unit with each bus's own
    voltage base: Y_pu[i, j] = Y[i, j] × V_i × V_j / S_base. The off-diagonal term
    gives the series element; what remains on each diagonal is an end shunt.
    """
    import pandapower as pp

    v1, v2 = float(net.bus.at[f, "vn_kv"]), float(net.bus.at[t, "vn_kv"])
    ys = 1.0 / z_ohm
    ys_pu = ys * v1 * v2 / S_BASE_MVA
    z_pu = 1.0 / ys_pu
    pp.create_impedance(net, f, t, rft_pu=z_pu.real, xft_pu=z_pu.imag, rtf_pu=z_pu.real, xtf_pu=z_pu.imag,
                        sn_mva=S_BASE_MVA, name=name)
    for bus, y_end, v in ((f, y1_s, v1), (t, y2_s, v2)):
        y_pu = (y_end + ys) * v * v / S_BASE_MVA - ys_pu
        if abs(y_pu) > 1e-12:
            pp.create_shunt(net, bus, q_mvar=-y_pu.imag * S_BASE_MVA, p_mw=y_pu.real * S_BASE_MVA, vn_kv=v,
                            name=f"{name} end shunt")


def _add_trafo(net, side1: int, side2: int, r_ohm, x_ohm, g_s, b_s, u2: float, rho: float, alpha: float,
               name: str) -> int:
    """Add one PowSyBl-style winding (ideal ratio at side 1, impedance in ohms on side 2).

    Returns 1 if the impedance had to be raised to the zero-impedance threshold.
    """
    import pandapower as pp

    v1, v2 = net.bus.at[side1, "vn_kv"], net.bus.at[side2, "vn_kv"]
    z_ohm = complex(float(r_ohm), float(x_ohm))
    y_mag = complex(float(g_s), float(b_s))  # magnetizing admittance on side 2, siemens
    tiny = 0
    if v2 <= v1:
        # side 2 is the LV side: pandapower LV = side 2, impedance stays on side 2.
        hv, lv = side1, side2
        vn_lv = u2
        vn_hv = u2 / rho
        z_lv = z_ohm
        y_lv = y_mag
        shift = -alpha
    else:
        # side 2 is the HV side: refer the impedance to side 1 (divide by rho^2).
        hv, lv = side2, side1
        vn_lv = u2 / rho
        vn_hv = u2
        z_lv = z_ohm / rho**2
        y_lv = y_mag * rho**2
        shift = alpha
    zb = vn_lv**2 / S_BASE_MVA
    z_pu = z_lv / zb
    if abs(z_pu) < ZERO_Z_PU:
        z_pu = complex(0.0, ZERO_Z_PU)
        tiny = 1
    vk = abs(z_pu) * 100
    vkr = z_pu.real * 100
    pfe_kw = max(y_lv.real, 0.0) * vn_lv**2 * 1000
    i0 = abs(y_lv) * vn_lv**2 / S_BASE_MVA * 100 if (y_lv.imag <= 0 and abs(y_lv) > 0) else 0.0
    pp.create_transformer_from_parameters(
        net, hv, lv, sn_mva=S_BASE_MVA, vn_hv_kv=vn_hv, vn_lv_kv=vn_lv, vk_percent=vk, vkr_percent=vkr,
        pfe_kw=pfe_kw, i0_percent=i0, shift_degree=shift, name=name)
    return tiny


def _machine_short_circuit(raw: RawMachine | None, dyr: DyrData | None, key, default_xdss: float):
    """Return (data source label, is_source, X''d on MBASE, R on MBASE) for one machine."""
    wmod = raw.wmod if raw else None
    if dyr and key in dyr.ibr:
        return "not a source (IBR)", False, float("nan"), float("nan")
    if wmod not in (None, 0):
        return "not a source (IBR)", False, float("nan"), float("nan")
    zr = raw.zr if raw else 0.0
    if dyr and key in dyr.xdss:
        return "dyr X''d", True, dyr.xdss[key][1], zr
    if raw and raw.zx > 0 and not (abs(raw.zx - 1.0) < 1e-12 and abs(raw.zr) < 1e-12):
        # ZX = 1.0 with ZR = 0 is the PSS/E default (data never entered).
        return "raw ZX", True, raw.zx, zr
    return "assumed", True, default_xdss, 0.0


def _gen_key(gid_full: str) -> tuple[int | None, str]:
    m = re.match(r"B(\d+)-G(.*)$", gid_full)
    if not m:
        return None, gid_full.strip()
    return int(m.group(1)), m.group(2).strip()


def _bus_number(bid: str) -> int | None:
    m = re.fullmatch(r"B(\d+)", bid)
    return int(m.group(1)) if m else None


def _frequency(path: Path) -> float:
    try:
        tok = _tokens(Path(path).read_text(errors="replace").splitlines()[0])
        f = float(tok[5])
        return f if f > 0 else 60.0
    except (IndexError, ValueError):
        return 60.0


# ---------------------------------------------------------------------------
# Readiness check: compare the converted power flow with PowSyBl's
# ---------------------------------------------------------------------------

@dataclass
class FlowComparison:
    max_dv_pu: float
    max_dangle_deg: float
    worst_bus: object
    n_buses: int
    converged: bool
    message: str = ""


def compare_power_flow(net, ps) -> FlowComparison:
    """Solve both models and compare bus voltage magnitudes and angles.

    PowSyBl is run with a single slack bus and generator reactive limits, to
    match pandapower's settings (enforce_q_lims=True).
    """
    import pandapower as pp

    _, lf = _pypowsybl()
    provider = {}
    try:
        slack = ps.get_extensions("slackTerminal")
        if len(slack):
            provider = {"slackBusSelectionMode": "NAME", "slackBusesIds": str(slack["bus_id"].iloc[0])}
    except Exception:
        pass
    params = lf.Parameters(distributed_slack=False, use_reactive_limits=True, provider_parameters=provider)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        res = lf.run_ac(ps, params)
    if str(res[0].status).split(".")[-1] != "CONVERGED":
        return FlowComparison(float("nan"), float("nan"), None, 0, False,
                              "PowSyBl's power flow of the .raw case did not converge.")
    work = copy.deepcopy(net)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            pp.runpp(work, enforce_q_lims=True, init="dc", numba=False)
    except Exception:
        return FlowComparison(float("nan"), float("nan"), None, 0, False,
                              "The converted network's power flow did not converge.")
    bb = ps.get_bus_breaker_view_buses()
    vls = ps.get_voltage_levels()
    slack_bus = net.gen.loc[net.gen["slack"], "bus"].iloc[0]
    slack_name = net.bus.at[slack_bus, "name"]
    ref_angle = None
    rows = []
    name_to_idx = {n: i for i, n in net.bus["name"].items()}
    for bid, row in bb.iterrows():
        num = _bus_number(bid)
        key = num if num is not None else bid
        if key not in name_to_idx or not math.isfinite(row["v_mag"]):
            continue
        vn = float(vls.at[row["voltage_level_id"], "nominal_v"])
        i = name_to_idx[key]
        rows.append((key, row["v_mag"] / vn, row["v_angle"], work.res_bus.at[i, "vm_pu"], work.res_bus.at[i, "va_degree"]))
        if key == slack_name:
            ref_angle = row["v_angle"]
    if not rows:
        return FlowComparison(float("nan"), float("nan"), None, 0, False, "No buses could be compared.")
    df = pd.DataFrame(rows, columns=["bus", "v_ps", "a_ps", "v_pp", "a_pp"])
    ref_angle = ref_angle if ref_angle is not None else 0.0
    pp_ref = work.res_bus.at[slack_bus, "va_degree"]
    dv = (df["v_ps"] - df["v_pp"]).abs()
    da = ((df["a_ps"] - ref_angle) - (df["a_pp"] - pp_ref)).abs()
    k = int(dv.idxmax())
    return FlowComparison(float(dv.max()), float(da.max()), df.at[k, "bus"], len(df), True)
