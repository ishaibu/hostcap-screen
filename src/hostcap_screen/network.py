"""Network loading and bus labelling."""

from __future__ import annotations

from pathlib import Path

import pandapower as pp
import pandapower.networks as pn


def load_network(case: str = "ieee39"):
    """Load a network.

    Supported inputs:
      * "ieee39"            built-in IEEE 39-bus (New England) test system
      * path to *.json      a pandapower network saved with pandapower.to_json
      * path to *.raw       PSS/E RAW file, versions 32, 33 and 35 (needs pypowsybl)
    """
    if case.lower() in ("ieee39", "case39", "ieee-39"):
        net = pn.case39()
        net.bus["label"] = [str(int(n)) for n in net.bus["name"]]  # IEEE numbering 1..39
        net["hostcap_case"] = "IEEE 39-bus (pandapower case39)"
        return net

    path = Path(case)
    if not path.exists():
        raise FileNotFoundError(f"Network file not found: {case}")
    suffix = path.suffix.lower()
    if suffix == ".json":
        net = pp.from_json(str(path))
    elif suffix == ".raw":
        net = load_psse(path)
    else:
        raise ValueError(f"Unsupported network format: {suffix}")
    add_bus_labels(net)
    net["hostcap_case"] = path.name
    return net


def add_bus_labels(net) -> None:
    """Give every bus a text label: its name if set, otherwise its index."""
    if "label" in net.bus.columns and net.bus["label"].notna().all():
        return
    labels = []
    for idx, name in zip(net.bus.index, net.bus["name"]):
        labels.append(str(name) if name is not None and str(name) not in ("", "nan", "None") else str(idx))
    if len(set(labels)) != len(labels):  # names not unique, fall back to index
        labels = [str(i) for i in net.bus.index]
    net.bus["label"] = labels


def label_to_index(net, label: str) -> int:
    hits = net.bus.index[net.bus["label"] == str(label)]
    if len(hits) != 1:
        labels = list(net.bus["label"])
        sample = ", ".join(labels[:5]) + (" …" if len(labels) > 5 else "")
        raise ValueError(f"Bus {label} is not in the network (bus labels are, for example: {sample}). "
                         "For PSS/E cases use the PSS/E bus numbers.")
    return int(hits[0])


def candidate_labels(net) -> list:
    """Buses screened by default: in service and not fictitious (star buses)."""
    ok = net.bus["in_service"]
    if "hc_candidate" in net.bus:
        ok = ok & net.bus["hc_candidate"].fillna(True).astype(bool)
    return list(net.bus.loc[ok, "label"])


def voltage_controlled_buses(net) -> set[int]:
    """Buses whose voltage is held by an in-service generator or slack source."""
    buses = set(net.ext_grid.loc[net.ext_grid.in_service, "bus"].astype(int))
    buses |= set(net.gen.loc[net.gen.in_service, "bus"].astype(int))
    return buses


def load_psse(path) -> object:
    """Read a PSS/E .raw case and prepare it for injection screening.

    The parser (psse.py, shared with LargeLoad-Screen) converts the case with
    PowSyBl. This function adds what hosting-capacity screening needs:
      * thermal ratings: PSS/E RATEA, kept by PowSyBl as each branch's
        permanent current limit, becomes the normal rating. Branches with no
        rating (RATEA = 0) are not monitored and are listed in the notes.
      * generator active power limits (PMAX, PMIN) for redispatch and pickup.
      * the power-flow check against PowSyBl's own solution of the case.
    """
    import math
    import warnings

    from .psse import compare_power_flow, generators_table, load_raw, loading_limits, read_raw_ratings

    from .psse import _quiet_native
    with warnings.catch_warnings(), _quiet_native():
        warnings.simplefilter("ignore")
        net, report, ps = load_raw(path)
    # short-circuit data notes (X''d) belong to fault studies, not to this tool
    notes = [x for x in report.notes if "X''d" not in x]

    # --- generator active power limits ------------------------------------
    g = generators_table(ps)
    lim = {f"gen {i.strip()}": (float(r["min_p"]), float(r["max_p"])) for i, r in g.iterrows()}
    for table in ("gen", "sgen"):
        df = net[table]
        df["min_p_mw"] = [lim.get(nm, (0.0, p))[0] for nm, p in zip(df["name"], df["p_mw"])]
        df["max_p_mw"] = [lim.get(nm, (0.0, p))[1] for nm, p in zip(df["name"], df["p_mw"])]

    # --- thermal ratings from PowSyBl permanent current limits ------------
    ol = loading_limits(ps)
    ol = ol[(ol["type"] == "CURRENT") & (ol["name"] == "permanent_limit") & (ol["value"] > 0)]
    amps = {}
    for _, r in ol.iterrows():
        amps.setdefault(r["element_id"].strip(), {})[str(r["side"])] = float(r["value"])
    sides = {1: "ONE", 2: "TWO", 3: "THREE"}

    net.line["hc_monitor"] = False
    for i in net.line.index:
        a = amps.get(str(net.line.at[i, "name"]).replace("line ", "", 1))
        if a:
            net.line.at[i, "max_i_ka"] = min(a.values()) / 1000.0
            net.line.at[i, "hc_monitor"] = True
    # Transformer rating in MVA = sqrt(3) x nominal kV of the limited side x amps,
    # with each side's nominal voltage taken from PowSyBl's own voltage levels.
    vls = ps.get_voltage_levels()["nominal_v"]
    side_kv = {}
    for tid, tr in ps.get_2_windings_transformers(all_attributes=True).iterrows():
        side_kv[tid.strip()] = {"ONE": float(vls[tr["voltage_level1_id"]]), "TWO": float(vls[tr["voltage_level2_id"]])}
    for tid, tr in ps.get_3_windings_transformers(all_attributes=True).iterrows():
        side_kv[tid.strip()] = {s: float(vls[tr[f"voltage_level{k}_id"]]) for k, s in sides.items()}

    def mva_of(tid, which):
        a, kv = amps.get(tid, {}), side_kv.get(tid, {})
        vals = [math.sqrt(3) * kv[s] * amp / 1000.0 for s, amp in a.items() if s in kv and (which is None or s == which)]
        return min(vals) if vals else None

    net.trafo["hc_monitor"] = False
    net.trafo["hc_rating_mva"] = math.nan
    for i in net.trafo.index:
        name = str(net.trafo.at[i, "name"]).replace("transformer ", "", 1)
        if " winding " in name:                                   # three-winding transformer leg
            tid, k = name.rsplit(" winding ", 1)
            mva = mva_of(tid, sides.get(int(k)))
        else:
            mva = mva_of(name, None)
        if mva:
            net.trafo.at[i, "hc_rating_mva"] = mva
            net.trafo.at[i, "hc_monitor"] = True

    # --- RATEB and RATEC (emergency ratings), kept as ratios to RATEA -----
    # The tool measures loading in percent of RATEA; a post-outage check
    # against RATEB divides that by RATEB / RATEA. A ratio is stored only
    # when both ratings are positive.
    raw_rates = read_raw_ratings(path)

    def rate_key(name: str) -> str | None:
        name = name.strip()
        if name.startswith("line "):
            eid = name[5:].strip()
        elif name.startswith("transformer "):
            eid = name[12:].strip()
        else:
            return None
        w = None
        if " winding " in eid:
            eid, w = eid.rsplit(" winding ", 1)
        if len(eid) < 3 or eid[1] != "-":
            return None
        key = eid[0] + ":" + eid[2:]
        return key + (":" + w if w else "")

    n_b = 0
    for tbl in (net.line, net.trafo):
        tbl["hc_ratio_b"] = math.nan
        tbl["hc_ratio_c"] = math.nan
        for i in tbl.index:
            k = rate_key(str(tbl.at[i, "name"]))
            ra, rb, rc = raw_rates.get(k, (0.0, 0.0, 0.0)) if k else (0.0, 0.0, 0.0)
            if ra > 0 and rb > 0:
                tbl.at[i, "hc_ratio_b"] = rb / ra
                n_b += 1
            if ra > 0 and rc > 0:
                tbl.at[i, "hc_ratio_c"] = rc / ra
    net["hostcap_rateb_count"] = n_b

    # star buses of three-winding transformers are fictitious: not screened or monitored
    net.bus["hc_candidate"] = [not str(nm).startswith("star ") for nm in net.bus["name"]]
    net.bus["hc_monitor"] = net.bus["hc_candidate"]

    n_un = int((~net.line["hc_monitor"]).sum() + (~net.trafo["hc_monitor"]).sum())
    if n_un:
        notes.append(f"{n_un} branch(es) have no thermal rating (RATEA = 0) and are not monitored for overloads.")
    if len(net.impedance):
        notes.append(f"{len(net.impedance)} per-unit branch(es) between different voltage levels are not monitored "
                     "for overloads.")
    n_mon = int(net.line["hc_monitor"].sum() + net.trafo["hc_monitor"].sum())
    notes.append(f"Ratings: RATEA (normal) for the base case. RATEB and RATEC read for {n_b} of {n_mon} monitored "
                 "branches; where the chosen post-outage rating is 0, RATEA times the criteria's emergency percent "
                 "is used instead.")
    with _quiet_native():
        cmp = compare_power_flow(net, ps)
    if cmp.converged:
        notes.append(f"Import check: re-solved power flow matches PowSyBl's solution of the case within "
                     f"{cmp.max_dv_pu:.1e} pu voltage and {cmp.max_dangle_deg:.1e} degrees angle "
                     f"({cmp.n_buses} buses).")
    else:
        notes.append("Import check could not be completed: " + cmp.message)
    add_bus_labels(net)
    net["hostcap_notes"] = notes
    return net
