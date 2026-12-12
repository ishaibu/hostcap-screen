"""Interactive dashboard: one self-contained HTML file that works offline.

The page follows the same design system as the other screening tools in this
suite (neutral grays, light and dark mode, sidebar navigation). HostCap-Screen
is identified by its indigo sidebar.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from html import escape
from importlib.resources import files
from pathlib import Path

import yaml

from . import __doi__, __version__
from .report import DISCLAIMER, factor_rows

FIXED_LAYOUTS = {"IEEE 39-bus (pandapower case39)": "layout_ieee39.yaml"}
AUTHOR = "Shaibu Ibrahim, P.E."
PRE_SHOWN = 500
LICENSE = "GPL-3.0-or-later"


# ------------------------------------------------------------------ map data
def _edges(net):
    edges = []
    for i in net.line.index:
        edges.append({"id": f"line:{i}", "a": str(net.bus.at[net.line.at[i, "from_bus"], "label"]),
                      "b": str(net.bus.at[net.line.at[i, "to_bus"], "label"]), "t": 0})
    for i in net.trafo.index:
        edges.append({"id": f"trafo:{i}", "a": str(net.bus.at[net.trafo.at[i, "hv_bus"], "label"]),
                      "b": str(net.bus.at[net.trafo.at[i, "lv_bus"], "label"]), "t": 1})
    return edges


def _positions(net, edges):
    """Bus positions in [0, 1] (y downward) and a note on where they come from."""
    labels = [str(x) for x in net.bus["label"]]
    name = FIXED_LAYOUTS.get(str(net.get("hostcap_case", "")))
    pos = None
    if name:
        data = yaml.safe_load(files("hostcap_screen.data").joinpath(name).read_text(encoding="utf-8"))
        cand = {str(b): (float(x), float(y)) for b, (x, y) in data["positions"].items()}
        if set(cand) == set(labels):
            pos, note = cand, "Bus positions follow the usual one-line drawing of this test system; they are not geographic."
    if pos is None:
        import networkx as nx
        g = nx.Graph()
        g.add_nodes_from(labels)
        g.add_edges_from((e["a"], e["b"]) for e in edges)
        lay = nx.kamada_kawai_layout(g) if len(labels) <= 150 else nx.spring_layout(g, seed=1)
        pos = {k: (float(v[0]), -float(v[1])) for k, v in lay.items()}
        note = "Bus positions are computed from the network connections (the case has no drawing); they are not geographic."
    xs = [p[0] for p in pos.values()]
    ys = [p[1] for p in pos.values()]
    sx, sy = (max(xs) - min(xs)) or 1.0, (max(ys) - min(ys)) or 1.0
    s = max(sx, sy)
    return {k: (round((x - min(xs)) / s, 4), round((y - min(ys)) / s, 4)) for k, (x, y) in pos.items()}, note, sx / s, sy / s


def map_data(net):
    edges = _edges(net)
    pos, note, w, h = _positions(net, edges)
    gen = {str(net.bus.at[b, "label"]) for b in net.gen.loc[net.gen.in_service, "bus"]}
    slack = {str(net.bus.at[b, "label"]) for b in net.ext_grid.loc[net.ext_grid.in_service, "bus"]}
    if "slack" in net.gen:
        slack |= {str(net.bus.at[b, "label"]) for b in net.gen.loc[net.gen.in_service & net.gen.slack.fillna(False).astype(bool), "bus"]}
    nodes = [{"bus": k, "x": x, "y": y, "g": int(k in gen), "s": int(k in slack)} for k, (x, y) in pos.items()]
    gens = {f"gen:{i}": str(net.bus.at[net.gen.at[i, "bus"], "label"]) for i in net.gen.index}
    return {"nodes": nodes, "edges": edges, "gens": gens, "note": note, "w": w, "h": h}


# ------------------------------------------------------------------ result data
def _num(x, nd=4):
    if x is None:
        return None
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else round(x, nd)


def _viol(v):
    return {"kind": v.kind, "el": v.element, "eid": v.element_id, "cond": v.condition,
            "oid": v.outage_id, "val": _num(v.value), "lim": _num(v.limit), "ff": v.flow_from,
            "rt": getattr(v, "rating", "")}


def _cluster(c):
    return {"name": c.name, "plants": {k: _num(v, 1) for k, v in c.plants.items()}, "req": _num(c.requested_mw, 1),
            "fits": bool(c.fits), "vreq": _viol(c.violations_at_request[0]) if c.violations_at_request else None,
            "nvreq": len(c.violations_at_request), "cap": _num(c.capability_mw, 1),
            "shares": {k: _num(v, 1) for k, v in c.shares.items()}, "b": _viol(c.binding) if c.binding else None,
            "status": c.status, "solo": {k: _num(v, 1) for k, v in c.solo.items()},
            "shared": [{"el": x["el"], "id": x["id"], "bind": bool(x["binding"]), "cond": x["cond"],
                        "f": {k: _num(100 * v, 1) for k, v in x["factors"].items()}} for x in c.shared],
            "warn": list(c.warnings)}


def dataset(name, screener, results, clusters=None):
    rows = []
    lin = getattr(screener, "linear", {}) or {}
    for r in results:
        b = r.binding
        rows.append({
            "bus": r.bus, "mw": _num(r.capability_mw, 1), "status": r.status,
            "b": _viol(b) if b else None,
            "q": _num(r.plant_q_mvar, 2), "ql": bool(r.plant_q_limited),
            "warn": list(r.warnings), "all": [_viol(v) for v in r.violations_at_limit[:40]],
            "nall": len(r.violations_at_limit),
            "nx": _num(r.next_mw, 1), "nb": _viol(r.next_binding) if r.next_binding else None, "nn": r.next_note,
            "lin": _num(lin[str(r.bus)]["est"], 1) if str(r.bus) in lin else None,
            "df": [{"el": t["element"], "eid": t["element_id"], "b": t["base_mw_per_100"], "n": t["n1_mw_per_100"],
                    "oc": t["n1_outage"], "oid": t["n1_outage_id"]} for t in factor_rows(screener, r.bus)],
        })
    c = screener.crit
    return {
        "name": name,
        "policy": c.preexisting_policy,
        "rows": rows,
        "clusters": [_cluster(x) for x in (clusters or [])],
        "rating": c.contingency_rating,
        "psse": bool("hc_ratio_b" in screener.base.line or "hc_ratio_b" in screener.base.trafo),
        "linonly": any(str(r.status).startswith("Linear") for r in results),
        # the most severe pre-existing violations (a stressed large case can have
        # tens of thousands); every one is in hostcap_results.json
        "pre": [_viol(v) for v in sorted(screener.preexisting, key=lambda v: -v.severity)[:PRE_SHOWN]],
        "npre": len(screener.preexisting),
        "studied": [{"name": screener.state_name(s), "id": f"{s[0]}:{s[1]}"} for s in screener.contingencies],
        "skipped": [{"name": n, "why": w} for n, w in screener.skipped],
        "settings": {
            "redispatch": screener.redispatch, "reactive": screener.reactive, "pf": screener.pf_limit,
            "pmax": screener.pmax, "tol": screener.tol,
            "headroom": None if math.isinf(screener.headroom) else _num(screener.headroom, 1),
            "genout": bool(screener.include_gen_outages), "next": bool(screener.next_limit),
            "qlim": bool(getattr(screener, "enforce_q", False)),
        },
        "criteria": {
            "profile": c.profile_name,
            "vn": [c.v_min_normal, c.v_max_normal], "vc": [c.v_min_contingency, c.v_max_contingency],
            "tn": c.thermal_normal_pct, "tc": c.thermal_limit_pct(True), "erat": c.emergency_rating_pct_of_normal,
            "tcp": c.thermal_contingency_pct,
            "tolpu": c.preexisting_tol_pu, "tolpct": c.preexisting_tol_pct, "minkv": c.monitor_min_kv,
            "bands": len(c.voltage_bands), "overrides": len(c.bus_overrides),
        },
    }


def dashboard_data(screener, datasets):
    return {
        "tool": "HostCap-Screen", "version": __version__, "doi": __doi__, "author": AUTHOR, "license": LICENSE,
        "case": str(screener.base.get("hostcap_case", "network")),
        "run": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "disclaimer": DISCLAIMER,
        "notes": list(screener.base.get("hostcap_notes", []) or []),
        "pickup": getattr(screener, "pickup_basis", "maximum MW"),
        "map": map_data(screener.base),
        "sets": datasets,
    }


def render_dashboard(data) -> str:
    payload = json.dumps(data, separators=(",", ":"), allow_nan=False)
    payload = payload.replace("</", "<\\/").replace("<!--", "<\\!--")   # cannot close the script tag
    title = f"HostCap-Screen · {escape(data['case'])}"
    return (TEMPLATE.replace("__TITLE__", title)
            .replace("__DATA__", payload))


def write_dashboard(path, screener, results, compare=None, clusters=None) -> None:
    """Write the dashboard. `compare` is an optional (name, screener, results[, clusters])
    for a second policy shown with a switch (used for the public demo)."""
    first = "Strict (pre-existing violations may not worsen)" if screener.crit.preexisting_policy == "worsen" \
        else "Lenient (pre-existing violations ignored)"
    sets = [dataset(first, screener, results, clusters)]
    if compare is not None:
        sets.append(dataset(*compare))
    Path(path).write_text(render_dashboard(dashboard_data(screener, sets)), encoding="utf-8")


# ------------------------------------------------------------------ page
TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>__TITLE__</title>
<script>try{var t=localStorage.getItem("hcs-theme");if(t==="light"||t==="dark")document.documentElement.setAttribute("data-theme",t);}catch(e){}</script>
<style>
:root{--link:#077a7d;--bg:#fff;--fg:#1d2939;--muted:#667085;--line:#e4e7ec;--card:#f8f9fb;--page:#eef1f4;--accent:#0a9396;
--ok:#079455;--okbg:#ecfdf3;--wk:#dc6803;--wkbg:#fffaeb;--vw:#d92d20;--vwbg:#fef3f2;
--side:#2b2a5e;--side-on:#3b3a7a;--side-fg:#d9d8f0;--side-mut:#a9a7d6;--side-hl:#a5a3ff;
--th:#4b48a8;--vo:#0a9396;--nl:#98a2b3;
--c0:#e3e2f6;--c1:#bdbaeb;--c2:#8f8ad8;--c3:#5d58bb;--c4:#2b2a5e;--cs:#6e6ab8}
/* Dark theme: chosen with the Auto/Light/Dark switch, or following the device in Auto */
:root[data-theme=dark]{--link:#2bb3b6;--bg:#101828;--fg:#f2f4f7;--muted:#98a2b3;--line:#344054;--card:#1d2939;--page:#0b1220;
--okbg:#0b3321;--wkbg:#3a2508;--vwbg:#3b1512;--side:#1c1b42;--side-on:#2c2b62;--th:#8a87e8;--vo:#3cc2c4;
--c0:#34336a;--c1:#4c49a0;--c2:#6f6bd2;--c3:#9f9bf2;--c4:#d6d4ff;--cs:#8a87e8;color-scheme:dark}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--link:#2bb3b6;--bg:#101828;--fg:#f2f4f7;--muted:#98a2b3;--line:#344054;--card:#1d2939;--page:#0b1220;
--okbg:#0b3321;--wkbg:#3a2508;--vwbg:#3b1512;--side:#1c1b42;--side-on:#2c2b62;--th:#8a87e8;--vo:#3cc2c4;
--c0:#34336a;--c1:#4c49a0;--c2:#6f6bd2;--c3:#9f9bf2;--c4:#d6d4ff;--cs:#8a87e8;color-scheme:dark}}
:root[data-theme=light]{color-scheme:light}
*{box-sizing:border-box}
html,body{margin:0}html{-webkit-text-size-adjust:100%;text-size-adjust:100%}
.theme{display:inline-flex;border:1px solid var(--line);border-radius:7px;overflow:hidden}
.theme button{font:inherit;font-size:13px;padding:6px 10px;border:0;background:var(--bg);color:var(--fg);cursor:pointer}
.theme button+button{border-left:1px solid var(--line)}
.theme button[aria-pressed=true]{background:var(--accent);color:#fff;font-weight:600}
body{font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;color:var(--fg);background:var(--page)}
h1,h2,h3{line-height:1.25;margin:0}
.skip{position:absolute;left:-999px}.skip:focus{left:8px;top:8px;z-index:20;background:var(--bg);padding:6px 10px}
.app{display:grid;grid-template-columns:224px minmax(0,1fr);min-height:100vh}
.side{position:sticky;top:0;height:100vh;overflow:auto;background:var(--side);color:var(--side-fg);display:flex;flex-direction:column;padding:18px 0 0;z-index:6}
.brand{padding:0 18px 14px;display:flex;gap:10px;align-items:flex-start}
.brand svg{flex:none;margin-top:3px}
.brand b{display:block;font-size:18px;color:#fff}
.brand small{display:block;font-size:12px;color:var(--side-mut);margin-top:2px}
.nav{display:flex;flex-direction:column}
.nav button{font:inherit;font-size:14px;text-align:left;display:flex;justify-content:space-between;align-items:center;gap:8px;
padding:9px 18px;border:0;border-left:3px solid transparent;background:none;color:var(--side-fg);cursor:pointer}
.nav button:hover{background:rgba(255,255,255,.07)}
.nav button[aria-current=page]{background:var(--side-on);border-left-color:var(--side-hl);color:#fff;font-weight:600}
button:focus-visible,input:focus-visible,select:focus-visible,tr:focus-visible,g.bus:focus-visible{outline:2px solid var(--side-hl);outline-offset:-2px}
.badge{font-size:11px;font-weight:600;border-radius:999px;padding:1px 7px;background:#4a4890;color:#fff;font-variant-numeric:tabular-nums}
.badge.wk{background:var(--wk)}.badge.vw{background:var(--vw)}.badge:empty{display:none}
.sfoot{margin-top:auto;padding:14px 18px;font-size:11.5px;color:var(--side-mut);line-height:1.5}
.main{min-width:0;display:flex;flex-direction:column}
.dtop{position:sticky;top:0;z-index:5;background:var(--bg);border-bottom:2px solid var(--accent)}
.dhead{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;padding:10px 22px}
.dhead h1{font-size:18px}.dhead .meta{font-size:13px;color:var(--muted)}
.dbtns{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.dbtn,select{font:inherit;font-size:13px;padding:6px 11px;border-radius:7px;border:1px solid var(--line);background:var(--bg);color:var(--fg);cursor:pointer}
.setsw{display:flex;gap:6px;align-items:center;font-size:13px;color:var(--muted);min-width:0;max-width:100%}
.setsw select{min-width:0;max-width:100%;text-overflow:ellipsis}
[hidden]{display:none!important}
.dbtns{min-width:0;max-width:100%}.dhead>div{min-width:0}
.tabs,.allmenu,.ftoggle{display:none}
svg.netmap line.e.df{stroke:var(--th)}
svg.netmap line.e.sh{stroke:var(--th);stroke-width:5px;stroke-opacity:.75}
svg.netmap .cring{fill:none;stroke:var(--th)}
.pill.ok{background:var(--okbg);color:var(--ok)}
.dfl li{display:flex;justify-content:space-between;gap:10px;font-size:13.5px;padding:3px 0;border-bottom:1px solid var(--line)}
.dfl li b{font-variant-numeric:tabular-nums;white-space:nowrap}
.tosens{color:var(--link);font-weight:600;text-decoration:none}
.ccard{cursor:pointer;border-left:4px solid transparent}.ccard.on{border-left-color:var(--th)}
.ccard+.ccard{margin-top:12px}
.chead{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:4px}.chead h3{font-size:16px}
.ccard .why{font-size:13.5px;margin:6px 0}
.cbars{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:8px 10px;align-items:center;margin:10px 0 6px;font-size:13px}
.cbars .n{font-variant-numeric:tabular-nums;white-space:nowrap;color:var(--muted)}
.cb{position:relative;height:16px;background:var(--card);border-radius:4px;overflow:visible}
.cs{position:absolute;left:0;top:0;bottom:0;background:var(--nl);opacity:.55;border-radius:4px}
.cc{position:absolute;left:0;top:4px;bottom:4px;background:var(--th);border-radius:3px}
.cr{position:absolute;top:-3px;bottom:-3px;width:0;border-left:3px solid var(--fg)}
.legend i.lsw{display:inline-block;width:18px;height:5px;border-radius:2px;background:var(--th);border:0;vertical-align:middle}
.showall{display:none}
.lbanner{margin:0 0 12px;padding:10px 14px;border-radius:10px;background:var(--wkbg);color:var(--fg);border:1px solid var(--line);font-size:13.5px}
.chips{display:flex;gap:6px;flex-wrap:wrap;padding:0 22px 10px}
.chip{font-size:12px;border:1px solid var(--line);border-radius:999px;padding:2px 9px;color:var(--muted);background:var(--card);max-width:100%;overflow-wrap:anywhere}
.chip b{color:var(--fg);font-weight:600}
.kpis{padding:12px 22px 0}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px}
.card{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:10px 14px;min-width:0}
.card .k{font-size:11px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}
.card .v{font-size:22px;font-weight:700;font-variant-numeric:tabular-nums}
.card .v.vw{color:var(--vw)}.card .v.wk{color:var(--wk)}
.card .sub{font-size:12.5px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
body:not(.v-overview) .card{padding:6px 12px}body:not(.v-overview) .card .v{font-size:17px}body:not(.v-overview) .card .sub{display:none}
.views{padding:14px 22px 26px;flex:1}
.view{display:none}.view.on{display:block}
.panel{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:14px 16px;min-width:0}
.panel+.panel{margin-top:14px}
.panel h2{font-size:16px;margin-bottom:6px}
.panel p.note{font-size:13px;color:var(--muted);margin:2px 0 10px}
.ov{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(280px,1fr);gap:14px;align-items:start}
.ov .panel+.panel{margin-top:0}
.mapwrap{border-radius:8px;background:var(--card);overflow:hidden;position:relative}
svg.netmap{display:block;width:100%;height:auto;touch-action:pan-y;user-select:none;-webkit-user-select:none}
svg.netmap.zoomed{touch-action:none;cursor:grab}svg.netmap.dragging{cursor:grabbing}
.netmap line{vector-effect:non-scaling-stroke}
.netmap .e{stroke:var(--nl);stroke-width:2;fill:none}.netmap .e.t{stroke-dasharray:4 4}
.zbtns{position:absolute;top:8px;right:8px;display:flex;flex-direction:column;gap:6px;z-index:2}
.zbtns button{font:600 17px/1 system-ui,sans-serif;width:38px;height:38px;border-radius:8px;border:1px solid var(--line);background:var(--bg);color:var(--fg);cursor:pointer;box-shadow:0 1px 3px rgba(0,0,0,.12)}
.zbtns button.fit{font-size:11px}
.zhint{position:absolute;left:8px;bottom:8px;font-size:11.5px;color:var(--muted);background:var(--bg);border-radius:6px;padding:2px 7px;opacity:.9;pointer-events:none}
.bfind{font:inherit;font-size:13px;padding:5px 9px;border:1px solid var(--line);border-radius:7px;background:var(--bg);color:var(--fg);width:110px}
.selbar{display:none;margin-top:10px;padding:9px 12px;border:1px solid var(--line);border-left:4px solid var(--side);border-radius:8px;background:var(--bg);font-size:13.5px}
.selbar b{font-variant-numeric:tabular-nums}.selbar a{color:var(--link);font-weight:600;white-space:nowrap}
.netmap .e.bind{stroke:var(--vw);stroke-width:6;stroke-linecap:round;animation:bindpulse 1.6s ease-in-out infinite}
.netmap .ants{stroke:#fff;stroke-width:2;stroke-dasharray:6 10;fill:none;pointer-events:none;animation:flow .9s linear infinite}
.netmap .e.out{stroke:var(--fg);stroke-width:3;stroke-dasharray:2 6;animation:fadeout 1.2s ease forwards}
.netmap .xmark{font-weight:700;fill:var(--fg);stroke:var(--card);stroke-width:3px;paint-order:stroke;text-anchor:middle;dominant-baseline:central}
.netmap .halo{fill:none;stroke:var(--vw);stroke-width:2.5;transform-box:fill-box;transform-origin:center;display:none;pointer-events:none}
.netmap g.bus.hl .halo{display:block;animation:pulse 1.8s ease-out infinite}
.mctl{display:flex;gap:10px 14px;flex-wrap:wrap;align-items:center;margin:0 0 10px;font-size:13px}
.seg{display:inline-flex;border:1px solid var(--line);border-radius:8px;overflow:hidden}
.seg button{font:inherit;font-size:13px;border:0;background:var(--bg);color:var(--muted);padding:5px 11px;cursor:pointer}
.seg button[aria-pressed=true]{background:var(--side);color:#fff}
.psl{accent-color:var(--accent);width:180px;vertical-align:middle}
.pv{font-variant-numeric:tabular-nums;min-width:64px;display:inline-block}
.pc,.nxv{color:var(--muted)}
.bars .gh{position:absolute;top:0;height:100%;border-radius:4px;background:repeating-linear-gradient(45deg,color-mix(in srgb,var(--th) 35%,transparent) 0 4px,transparent 4px 8px)}
.bars .tr .br{position:relative;z-index:1}
.netmap g.bus{cursor:pointer}.netmap .hit{fill:transparent}
.netmap .node{stroke:var(--cs);stroke-width:1.5;transition:fill .35s ease}
.netmap g.bus.sel .node{stroke:var(--fg)}
.netmap g.bus.vb .ring{stroke:var(--vw);stroke-width:3;fill:none}
.netmap text{fill:var(--muted);paint-order:stroke;stroke:var(--card);stroke-width:3px;stroke-linejoin:round}
.netmap text.mw{font-weight:600;fill:var(--fg)}
.legend{display:flex;gap:6px 14px;flex-wrap:wrap;font-size:12.5px;color:var(--muted);margin-top:8px;align-items:center}
.legend i{display:inline-block;width:12px;height:12px;border-radius:50%;margin-right:4px;vertical-align:-1px}
.legend i.sq{border-radius:2px}.legend i.ln{width:18px;height:0;border-radius:0;border-top:4px solid var(--vw)}
.legend i.ld{width:18px;height:0;border-radius:0;border-top:3px dotted var(--fg)}
.det h3{font-size:17px;margin-bottom:8px}
.dgrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px 12px;margin:6px 0 10px}
.dgrid>div>span{display:block;font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}
.dgrid b{font-variant-numeric:tabular-nums;font-weight:600}
.det .why{font-size:13.5px;margin:6px 0}
.det .empty{color:var(--muted);font-size:13.5px}
.pill{display:inline-block;font-size:11.5px;font-weight:600;border-radius:999px;padding:1px 8px;white-space:nowrap}
.pill.th{background:color-mix(in srgb,var(--th) 15%,transparent);color:var(--th)}
.pill.vo{background:color-mix(in srgb,var(--vo) 15%,transparent);color:var(--vo)}
.pill.nl{background:var(--card);color:var(--muted)}.pill.nc{background:var(--vwbg);color:var(--vw)}
.pill.wk{background:var(--wkbg);color:var(--wk)}.pill.vw{background:var(--vwbg);color:var(--vw)}
.tw{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:13.5px}
th,td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{font-size:11.5px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);font-weight:600;white-space:nowrap}
th.s{cursor:pointer}th.s:after{content:" ↕";opacity:.4}th.s.asc:after{content:" ↑";opacity:1}th.s.desc:after{content:" ↓";opacity:1}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
tbody tr.click{cursor:pointer}tbody tr.click:hover td{background:var(--card)}tr.sel td{background:var(--card);font-weight:600}
.tools{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:0 0 10px;font-size:13px}
.tools input[type=search]{font:inherit;font-size:13px;padding:5px 9px;border:1px solid var(--line);border-radius:7px;background:var(--bg);color:var(--fg);min-width:200px}
.bars{display:grid;grid-template-columns:auto minmax(120px,1fr) auto;gap:5px 10px;align-items:center;font-size:13px}
.bars .nm{white-space:nowrap;font-weight:600}
.bars .tr{height:14px;background:var(--card);border-radius:4px;position:relative;overflow:hidden;cursor:pointer}
.bars .br{height:100%;border-radius:4px}
.bars .br.th{background:var(--th)}.bars .br.vo{background:var(--vo)}.bars .br.nl{background:var(--nl)}.bars .br.nc{background:var(--vw)}
.bars .n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.kv{display:grid;grid-template-columns:max-content 1fr;gap:4px 16px;font-size:14px}
.kv dt{color:var(--muted)}.kv dd{margin:0}
ul.plain{margin:4px 0;padding-left:18px;font-size:14px}
.disc{font-size:13px;background:var(--card);border-left:4px solid var(--accent);padding:8px 12px;border-radius:4px;margin-bottom:12px}
.pfoot{padding:12px 22px 18px;font-size:12px;color:var(--muted);border-top:1px solid var(--line);background:var(--bg)}
.pfoot a{color:var(--link);text-decoration:underline;text-underline-offset:2px}
@keyframes fade{from{opacity:0}}
@keyframes rise{from{opacity:0;transform:translateY(8px)}}
@keyframes grow{from{width:0}}
@keyframes pop{0%{transform:scale(0)}70%{transform:scale(1.3)}100%{transform:scale(1)}}
@keyframes pulse{0%{transform:scale(1);opacity:.8}100%{transform:scale(2.4);opacity:0}}
@keyframes flow{to{stroke-dashoffset:-32}}
@keyframes bindpulse{50%{stroke-opacity:.55}}
@keyframes fadeout{from{opacity:1}to{opacity:.35}}
body.intro .card{animation:rise .5s ease both}
body.intro .card:nth-child(2){animation-delay:.06s}body.intro .card:nth-child(3){animation-delay:.12s}
body.intro .card:nth-child(4){animation-delay:.18s}body.intro .card:nth-child(5){animation-delay:.24s}body.intro .card:nth-child(6){animation-delay:.3s}
body.intro .netmap .e{animation:fade .6s ease both}
body.intro .netmap .node{transform-box:fill-box;transform-origin:center;animation:pop .45s ease-out both}
body.intro .netmap text{animation:fade .5s ease 1s both}
body.intro .bars .br{animation:grow .8s cubic-bezier(.2,.8,.2,1) both}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
@media (max-width:860px){
 .app{grid-template-columns:minmax(0,1fr)}
 .side{position:sticky;top:0;height:auto;overflow:visible;padding:8px 0 0;padding-top:max(8px,env(safe-area-inset-top));min-width:0;max-width:100vw}
 .brand{padding:0 14px 4px;align-items:center;gap:9px}.brand svg{margin-top:0;width:21px;height:21px}
 .brand>div{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;min-width:0}.brand b{font-size:17px}.brand small{margin-top:0}
 .nav{display:none}
 .tabs{display:flex;align-items:center;padding:0 6px 6px;min-width:0}
 .tabs button{font:inherit;font-size:14px;flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;background:none;border:0;
  border-bottom:2px solid transparent;color:var(--side-fg);padding:7px 9px;cursor:pointer}
 .tabs button[aria-current=page]{color:#fff;font-weight:600;border-bottom-color:var(--side-hl)}
 .tabs .all{margin-left:auto;flex:0 0 auto;max-width:48%;border:1px solid rgba(255,255,255,.5);border-radius:999px;padding:4px 12px}
 .tabs .all.on{background:var(--side-on);color:#fff;font-weight:600;border-color:var(--side-hl)}
 .allmenu:not([hidden]){display:block;position:absolute;right:8px;top:100%;z-index:30;background:var(--bg);color:var(--fg);border:1px solid var(--line);
  border-radius:12px;box-shadow:0 12px 30px rgba(16,24,40,.22);padding:6px;min-width:240px;max-width:calc(100vw - 16px);max-height:70vh;overflow:auto}
 .allmenu button{font:inherit;font-size:15px;display:flex;width:100%;justify-content:space-between;align-items:center;gap:10px;background:none;border:0;
  color:var(--fg);padding:10px 12px;border-radius:8px;cursor:pointer;text-align:left}
 .allmenu button:hover,.allmenu button[aria-current=page]{background:var(--card)}
 .allmenu .sep{border-top:1px solid var(--line);margin:6px 4px}
 .sfoot{display:none}.ov{grid-template-columns:minmax(0,1fr)}.dtop{position:static}
 .kv{grid-template-columns:minmax(0,1fr)}.kv dd{margin-bottom:6px;overflow-wrap:anywhere}
 .disc,.panel p,.why{overflow-wrap:anywhere}
 .views,.kpis,.dhead,.chips{padding-left:12px;padding-right:12px}
 .selbar{display:block}
 .dhead h1{font-size:16px}
 .cards{grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:8px}
 .card .v{font-size:19px}
 #rt th:first-child,#rt td:first-child{position:sticky;left:0;background:var(--bg);z-index:1}
 #rt tr.sel td:first-child{background:var(--card)}
}
@media (max-width:640px){
 .ftoggle{display:flex;width:100%;justify-content:space-between;align-items:center;gap:10px;font:inherit;font-size:13.5px;text-align:left;
  background:var(--card);color:var(--fg);border:1px solid var(--line);border-radius:10px;padding:8px 12px;cursor:pointer}
 .ftoggle b{color:var(--link);flex:none}.ftoggle span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
 .dtop:not(.open) .dbtns,.dtop:not(.open) .chips{display:none}
 .dbtns #csv,.dbtns #prt{display:none}
 .dhead{padding-top:8px;padding-bottom:8px;gap:8px}.dhead .meta{font-size:12.5px}
}
@media (max-width:640px){
 .tbl.sc thead{display:none}.tbl.sc,.tbl.sc tbody,.tbl.sc tr,.tbl.sc td{display:block}
 .tbl.sc tr{display:grid;grid-template-columns:1fr 1fr;gap:4px 12px;border:1px solid var(--line);border-radius:12px;padding:10px 12px;margin:0 0 8px}
 .tbl.sc td{border:0;padding:0;text-align:left!important;min-width:0}
 .tbl.sc td::before{content:attr(data-l);display:block;font-size:10px;font-weight:700;letter-spacing:.05em;text-transform:uppercase;color:var(--muted)}
 .tbl.sc td.c-id{grid-column:1/-1;font-weight:700}.tbl.sc td.c-id::before{display:none}.tbl.sc td.why{grid-column:1/-1}
 .tw:has(.tbl.sc){overflow:visible}.tbl.sc{min-width:0!important}
 body:not(.v-overview) .kpis{display:none}
 #dft:not(.all) tbody tr:nth-child(n+6){display:none}
 .showall{display:block;width:100%;font:inherit;font-size:14px;padding:9px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--link);font-weight:600;cursor:pointer;margin:2px 0 8px}
 .cbars{grid-template-columns:auto minmax(0,1fr);}.cbars .n{grid-column:2;margin-top:-6px;font-size:12px}
}
@media (max-width:480px){
 .dbtn,.theme button,select{font-size:12.5px;padding:5px 8px}
 .panel{padding:12px}.views{padding-top:10px}
 .psl{width:150px}
}
@media print{
 *{animation:none!important;transition:none!important}
 :root,:root[data-theme=dark]{--link:#077a7d;--bg:#fff;--fg:#1d2939;--muted:#667085;--line:#e4e7ec;--card:#f8f9fb;--page:#fff;--side:#2b2a5e;--th:#4b48a8;--vo:#0a9396;
  --c0:#e3e2f6;--c1:#bdbaeb;--c2:#8f8ad8;--c3:#5d58bb;--c4:#2b2a5e;--cs:#6e6ab8;--okbg:#ecfdf3;--wkbg:#fffaeb;--vwbg:#fef3f2;color-scheme:light}
 .side,.dbtns,.tools,.mctl,.zbtns,.zhint,.selbar,.ftoggle,.allmenu{display:none!important}.app{display:block}.dtop{position:static;border-bottom:1px solid #999}
 body{background:#fff}.view{display:block!important;break-before:page}.view:first-child{break-before:auto}
 .panel{break-inside:avoid}.ov{grid-template-columns:1fr}.tw{overflow:visible}
}
</style></head>
<body class="v-overview">
<a class="skip" href="#main">Skip to content</a>
<div class="app">
<aside class="side" aria-label="Views">
 <div class="brand">
  <svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true"><path d="M3 19a10 10 0 0 1 20 0" fill="none" stroke="#a5a3ff" stroke-width="2.6" stroke-linecap="round"/><path d="M13 19l5.5-6.5" stroke="#fff" stroke-width="2.4" stroke-linecap="round"/><circle cx="13" cy="19" r="2.2" fill="#fff"/></svg>
  <div><b>HostCap-Screen</b><small>Hosting capacity dashboard</small></div>
 </div>
 <nav class="nav" id="nav" aria-label="Views"></nav>
 <div class="tabs" id="tabs" role="navigation" aria-label="Views"></div>
 <div class="allmenu" id="allmenu" hidden></div>
 <div class="sfoot">Screening results, not a study. Criteria are user values.</div>
</aside>
<div class="main">
 <div class="dtop">
  <div class="dhead">
   <div><h1>Hosting capacity screening results</h1><div class="meta" id="meta"></div></div>
   <button class="ftoggle" id="ftoggle" type="button" aria-expanded="false" aria-controls="dbtns"><span id="fsum"></span><b>Edit ▾</b></button>
   <div class="dbtns" id="dbtns">
    <label class="setsw" id="setsw" hidden>Results <select id="setsel"></select></label>
    <div class="theme" role="group" aria-label="Color theme"><button type="button" data-theme="auto" title="Follow the device setting">Auto</button><button type="button" data-theme="light">Light</button><button type="button" data-theme="dark">Dark</button></div>
    <button class="dbtn" id="csv" type="button">Download CSV</button>
    <button class="dbtn" id="prt" type="button">Print / PDF</button>
   </div>
  </div>
  <div class="chips" id="chips"></div>
 </div>
 <div class="kpis"><div class="cards" id="cards"></div></div>
 <main class="views" id="main"></main>
 <footer class="pfoot" id="pfoot"></footer>
</div>
</div>
<script id="data" type="application/json">__DATA__</script>
<script>
(function(){
"use strict";
const D=JSON.parse(document.getElementById("data").textContent);
let S=D.sets[0], sel=null, sortK="mw", sortD=1, q="", mode="cap", proj=100;
const $=id=>document.getElementById(id);
const esc=s=>String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const f0=x=>x==null?"–":Number(x).toLocaleString("en-US",{maximumFractionDigits:0});
const f3=x=>x==null?"–":Number(x).toFixed(3);
const unit=k=>k&&k.startsWith("voltage")?"pu":"%";
const fv=(v,k)=>v==null?"–":(unit(k)==="pu"?Number(v).toFixed(4)+" pu":Number(v).toFixed(2)+" %");
const typ=r=>!r.b?"nl":(r.b.kind.startsWith("voltage")?"vo":(r.b.kind.startsWith("thermal")?"th":(r.b.kind==="non_convergence"?"nc":"nl")));
const TYPN={th:"Thermal",vo:"Voltage",nc:"Did not converge",nl:"No network limit"};
const KIND={voltage_low:"Low voltage",voltage_high:"High voltage",thermal_line:"Line overload",thermal_trafo:"Transformer overload",non_convergence:"Load flow did not converge"};
let VIEWS=[];
function setViews(){VIEWS=[["overview","Overview"],["map","Network map"],["rank","Rankings"],["sens","Sensitivities"]].concat(S.clusters&&S.clusters.length?[["clus","Clusters"]]:[]).concat([["table","Results table"],["pre","Pre-existing issues"],["outages","Outages"],["method","Method & assumptions"]]);}
let dfMode="n1", selC=0;

/* ---------- colors ----------
   Capability mode: fixed MW bins on one indigo scale (deeper = more room),
   so a color means the same MW in every run.
   My project mode: status colors, since fit / tight / no fit is a result. */
const BINS=[25,100,250,500];
function cbin(mw){if(mw==null)return -1;let i=0;while(i<BINS.length&&mw>=BINS[i])i++;return i;}
function pclass(mw){if(mw==null)return "na";if(mw<proj)return "no";if(mw<proj*1.1)return "tight";return "fit";}
const PC={fit:"var(--ok)",tight:"var(--wk)",no:"var(--vw)",na:"var(--nl)"};
const PN={fit:"fits",tight:"fits, under 10% margin",no:"does not fit",na:"not screened"};
function lowest5(){return new Set([...S.rows].filter(r=>r.mw!=null).sort((a,b)=>a.mw-b.mw).slice(0,5).map(r=>r.bus));}
function nodeFill(r){if(!r||r.mw==null)return "var(--nl)";return mode==="proj"?PC[pclass(r.mw)]:CV[cbin(r.mw)];}
function haloOn(r,low){if(!r||r.mw==null)return false;return mode==="proj"?pclass(r.mw)==="no":low.has(r.bus);}
const CV=["var(--c0)","var(--c1)","var(--c2)","var(--c3)","var(--c4)"];

/* ---------- shell ---------- */
function shell(){
 setViews();
 $("meta").textContent=S.rows.length+" bus(es) screened · "+D.case+" · "+D.run;
 const st=S.settings, c=S.criteria;
 $("chips").innerHTML=[
  ["Redispatch",st.redispatch==="proportional"?"proportional":"slack only"],
  ["Reactive",st.reactive==="voltage"?"voltage control ±"+st.pf+" pf":"unity pf"],
  ["Pre-existing",S.policy==="worsen"?"strict":"ignored"],
  ["Generator Q limits",st.qlim?"enforced":"not enforced"],
  ["Criteria",c.profile]
 ].map(([k,v])=>`<span class="chip">${esc(k)}: <b>${esc(v)}</b></span>`).join("");
 $("fsum").textContent=[S.policy==="worsen"?"Strict":"Lenient",st.reactive==="voltage"?"±"+st.pf+" pf":"unity pf",st.qlim?"Q limits on":"Q limits off"].join(" · ");
 if(D.sets.length>1){$("setsw").hidden=false;$("setsel").innerHTML=D.sets.map((s,i)=>`<option value="${i}">${esc(s.name)}</option>`).join("");$("setsel").value=String(D.sets.indexOf(S));}
 const cite=D.doi?`Cite: <a href="https://doi.org/${esc(D.doi)}">doi:${esc(D.doi)}</a>`:"Cite: see the repository's CITATION.cff";
 $("pfoot").innerHTML=`Screening only · HostCap-Screen v${esc(D.version)} · Developed by ${esc(D.author)} · ${cite} · ${esc(D.license)}`;
 const m=$("main");
 m.innerHTML=VIEWS.map(([k])=>`<section class="view" id="v-${k}" aria-labelledby="h-${k}"></section>`).join("");
}
function nav(){
 const nPre=S.npre??S.pre.length, nSk=S.skipped.length, nNo=(S.clusters||[]).filter(c=>!c.fits).length;
 const badge={pre:[nPre,nPre?"wk":""],outages:[nSk,""],clus:[nNo,nNo?"vw":""]};
 $("nav").innerHTML=VIEWS.map(([k,t])=>{const b=badge[k];return `<button type="button" data-v="${k}">${esc(t)}<span class="badge ${b?b[1]:""}">${b&&b[0]?f0(b[0]):""}</span></button>`}).join("");
 $("nav").querySelectorAll("button").forEach(b=>b.onclick=()=>show(b.dataset.v));
}
/* Phones and tablets: three fixed tabs and a menu that holds every view,
   the badges, and the print and CSV actions (same pattern as the other
   suite dashboards). The menu button names the current view when it is
   not one of the three tabs. */
const SHORT={overview:"Overview",map:"Map",rank:"Rankings",sens:"Sensitivities",clus:"Clusters",table:"Results",pre:"Pre-existing",outages:"Outages",method:"Method"};
function tabs(k){
 const nPre=S.npre??S.pre.length, nSk=S.skipped.length;
 const nNo=(S.clusters||[]).filter(c=>!c.fits).length;
 const badge={pre:[nPre,nPre?"wk":""],outages:[nSk,""],clus:[nNo,nNo?"vw":""]};
 const first=["overview","map","rank"], inFirst=first.includes(k), m=$("allmenu");
 $("tabs").innerHTML=first.map(v=>`<button type="button" data-v="${v}"${v===k?' aria-current="page"':""}>${SHORT[v]}</button>`).join("")+
  `<button type="button" class="all${inFirst?"":" on"}" id="allbtn" aria-haspopup="true" aria-expanded="${!m.hidden}" aria-label="All views">${inFirst?"More":esc(SHORT[k]||k)} ▾</button>`;
 m.innerHTML=VIEWS.map(([v,t])=>{const b=badge[v];return `<button type="button" data-v="${v}"${v===k?' aria-current="page"':""}><span>${esc(t)}</span><span class="badge ${b?b[1]:""}">${b&&b[0]?f0(b[0]):""}</span></button>`}).join("")+
  `<div class="sep"></div><button type="button" id="mprint"><span>Print / PDF</span></button><button type="button" id="mcsv"><span>Download CSV</span></button>`;
 $("tabs").querySelectorAll("[data-v]").forEach(b=>b.onclick=()=>{m.hidden=true;show(b.dataset.v);});
 m.querySelectorAll("[data-v]").forEach(b=>b.onclick=()=>{m.hidden=true;show(b.dataset.v);window.scrollTo(0,0);});
 $("allbtn").onclick=e=>{e.stopPropagation();m.hidden=!m.hidden;e.currentTarget.setAttribute("aria-expanded",String(!m.hidden));};
 $("mprint").onclick=()=>{m.hidden=true;window.print();};$("mcsv").onclick=()=>{m.hidden=true;csv();};
}
document.addEventListener("click",e=>{const m=$("allmenu");if(!m.hidden&&!m.contains(e.target))m.hidden=true;});
document.addEventListener("keydown",e=>{if(e.key==="Escape"){const m=$("allmenu");if(!m.hidden){m.hidden=true;const b=$("allbtn");if(b)b.focus();}}});
function show(k){
 tabs(k);
 document.querySelectorAll(".view").forEach(v=>v.classList.toggle("on",v.id==="v-"+k));
 $("nav").querySelectorAll("button").forEach(b=>{if(b.dataset.v===k)b.setAttribute("aria-current","page");else b.removeAttribute("aria-current");});
 const intro=document.body.classList.contains("intro");document.body.className="v-"+k+(intro?" intro":"");
 /* Bookmarkable view in the address bar. Sandboxed previews (e.g. embedded
    viewers) forbid this, so it is skipped silently there. */
 try{if(location.hash!=="#"+k)history.replaceState(null,"","#"+k);}catch(e){}
}

/* ---------- KPI cards ---------- */
function cards(){
 const r=S.rows.filter(x=>x.mw!=null), v=r.map(x=>x.mw).sort((a,b)=>a-b);
 const med=v.length?(v.length%2?v[(v.length-1)/2]:(v[v.length/2-1]+v[v.length/2])/2):null;
 const hi=r.reduce((a,b)=>!a||b.mw>a.mw?b:a,null), lo=r.reduce((a,b)=>!a||b.mw<a.mw?b:a,null);
 const nth=r.filter(x=>typ(x)==="th").length, nvo=r.filter(x=>typ(x)==="vo").length;
 const C=[
  ["Buses screened",S.rows.length,"","search max "+f0(S.settings.pmax)+" MW"],
  ["Highest capability",hi?f0(hi.mw)+" MW":"–","","bus "+(hi?hi.bus:"–")],
  ["Median capability",med!=null?f0(med)+" MW":"–","",""],
  ["Lowest capability",lo?f0(lo.mw)+" MW":"–","","bus "+(lo?lo.bus:"–")],
  ["Binding limit type",nth+" / "+nvo,"","thermal / voltage"],
  ["Pre-existing issues",f0(S.npre??S.pre.length),(S.npre??S.pre.length)?"wk":"","at 0 MW added"]];
 $("cards").innerHTML=C.map(([k,v,c,s])=>`<div class="card"><div class="k">${esc(k)}</div><div class="v ${c}">${esc(v)}</div><div class="sub">${esc(s)}</div></div>`).join("");
}

/* ---------- network map ----------
   Zoom and pan change the SVG viewBox. Bus dots, labels and lines are sized
   for the screen (not the drawing), so they stay readable on phones; labels
   appear once there is room for them. Zoom state survives re-renders. */
const MW_=900;
const MH_=()=>{const M=D.map;return Math.max(380,Math.round(MW_*M.h/Math.max(M.w,.01)*0.92));};
const ZM={};
function zstate(key){return ZM[key]||(ZM[key]={s:1,cx:MW_/2,cy:MH_()/2});}
function vbox(z){const H=MH_(),w=MW_/z.s,h=H/z.s;const x=Math.min(Math.max(z.cx-w/2,0),MW_-w),y=Math.min(Math.max(z.cy-h/2,0),H-h);z.cx=x+w/2;z.cy=y+h/2;return [x,y,w,h];}
function mapPx(key){const el=document.querySelector('.mapwrap[data-k="'+key+'"]');const w=el&&el.clientWidth;return w>0?w:Math.min(Math.max(window.innerWidth-40,280),900);}
function busPos(){const M=D.map,H=MH_(),P=34,sx=x=>P+x/Math.max(M.w,.01)*(MW_-2*P),sy=y=>P+y/Math.max(M.h,.01)*(H-2*P);const pos={};M.nodes.forEach(n=>pos[n.bus]=[sx(n.x),sy(n.y)]);return pos;}
function mapSVG(big,key){
 const M=D.map, H=MH_(), z=zstate(key), [vx,vy,vw,vh]=vbox(z);
 const eff=mapPx(key)*z.s/MW_;                       /* screen px per drawing unit */
 const clamp=(v,a,b)=>Math.min(Math.max(v,a),b);
 const rad=clamp(6.5/eff,big?8:7,18), fs=clamp(11.5/eff,9,40), fsm=clamp(10.5/eff,8,36);
 const showLbl=eff>=0.5, showMW=big&&eff>=0.7, hit=Math.max(rad+3,Math.min(21/eff,30));
 const pos=busPos();
 const byBus={};S.rows.forEach(r=>byBus[r.bus]=r);
 const cur=sel?byBus[sel]:null;
 const C=key==="clus"?(S.clusters||[])[selC]:null;
 let b=key==="clus"?(C&&C.b):(key==="sens"?null:(cur&&cur.b?cur.b:null));
 const bid=b?b.eid:"";
 /* sensitivities: line width shows the MW share of the selected bus's plant */
 const dfm={};let dfo="";
 if(key==="sens"&&cur&&cur.df){cur.df.forEach(d=>{const v=dfMode==="n1"&&d.n!=null?d.n:d.b;dfm[d.eid]=Math.abs(v);});
  if(dfMode==="n1"&&cur.df[0]&&cur.df[0].n!=null)dfo=cur.df[0].oid||"";}
 const oid=key==="sens"?dfo:(b?b.oid:"");
 const clb=new Set(C?Object.keys(C.plants):[]), shid=new Set(C?C.shared.map(x=>x.id):[]);
 const outs=new Set(oid&&!oid.startsWith("gen:")?oid.split(","):[]);
 const outGenBus=oid.startsWith("gen:")?M.gens[oid]:null, low=lowest5();
 const ne=Math.max(M.edges.length,1), nn=Math.max(M.nodes.length,1);
 let s=`<svg class="netmap${z.s>1.001?" zoomed":""}" data-k="${key}" viewBox="${vx.toFixed(1)} ${vy.toFixed(1)} ${vw.toFixed(1)} ${vh.toFixed(1)}" role="img" aria-label="Network map, buses colored by injection capability"><g>`, top="";
 M.edges.forEach((e,i)=>{const a=pos[e.a],c=pos[e.b];if(!a||!c)return;
  const isB=e.id===bid, isO=outs.has(e.id), fdv=dfm[e.id], isS=shid.has(e.id)&&!isB;
  const cls="e"+(e.t?" t":"")+(isB?" bind":"")+(isO?" out":"")+(fdv!=null&&fdv>=1?" df":"")+(isS?" sh":"");
  const d=fdv!=null&&fdv>=1?`style="stroke-width:${(1.5+Math.min(fdv,100)/100*9).toFixed(1)}px;stroke-opacity:${(0.35+Math.min(fdv,60)/60*0.65).toFixed(2)}"`:`style="animation-delay:${Math.round(i*700/ne)}ms"`;
  s+=`<line class="${cls}" ${isB||isO?"":d} x1="${a[0].toFixed(1)}" y1="${a[1].toFixed(1)}" x2="${c[0].toFixed(1)}" y2="${c[1].toFixed(1)}"><title>${esc((e.t?"Transformer ":"Line ")+e.a+"-"+e.b+(fdv!=null?" · "+fdv.toFixed(1)+" MW per 100 MW":""))}</title></line>`;
  if(isB){/* moving dashes run from the bus the power flows from */
   const [p1,p2]=b.ff===e.b?[c,a]:[a,c];
   top+=`<line class="ants" x1="${p1[0].toFixed(1)}" y1="${p1[1].toFixed(1)}" x2="${p2[0].toFixed(1)}" y2="${p2[1].toFixed(1)}"/>`;}
  if(isO)top+=`<text class="xmark" style="font-size:${(fs*1.4).toFixed(1)}px" x="${((a[0]+c[0])/2).toFixed(1)}" y="${((a[1]+c[1])/2).toFixed(1)}">✕</text>`;});
 s+="</g>"+top;
 M.nodes.forEach((n,i)=>{const [x,y]=pos[n.bus],r=byBus[n.bus],fill=nodeFill(r);
  const isb=bid==="bus:"+n.bus, nsw=((n.bus===sel?3:1.5)/eff).toFixed(2);
  const st=`style="animation-delay:${300+Math.round(i*900/nn)}ms;stroke-width:${nsw}"`;
  const shape=n.g||n.s?`<rect class="node" ${st} x="${(x-rad).toFixed(1)}" y="${(y-rad).toFixed(1)}" width="${(2*rad).toFixed(1)}" height="${(2*rad).toFixed(1)}" rx="${(rad/4).toFixed(1)}" fill="${fill}"/>`:`<circle class="node" ${st} cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${rad.toFixed(1)}" fill="${fill}"/>`;
  const tip=r?`Bus ${n.bus}: ${f0(r.mw)} MW`+(r.b?` · ${KIND[r.b.kind]||r.b.kind}: ${r.b.el}`:""):`Bus ${n.bus}: not screened`;
  const lsw=(3/eff).toFixed(2);
  s+=`<g class="bus${n.bus===sel&&key!=="clus"?" sel":""}${isb?" vb":""}${key!=="clus"&&key!=="sens"&&haloOn(r,low)?" hl":""}${clb.has(n.bus)?" cl":""}" data-bus="${esc(n.bus)}" tabindex="0" role="button" aria-label="${esc(tip)}"><title>${esc(tip)}</title><circle class="hit" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${hit.toFixed(1)}"/><circle class="halo" style="stroke-width:${(2.5/eff).toFixed(2)}" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${rad.toFixed(1)}"/>${isb?`<circle class="ring" style="stroke-width:${(3/eff).toFixed(2)}" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${(rad*1.7).toFixed(1)}"/>`:""}${clb.has(n.bus)?`<circle class="cring" style="stroke-width:${(3/eff).toFixed(2)}" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${(rad*1.75).toFixed(1)}"/>`:""}${shape}${showLbl?`<text style="font-size:${fs.toFixed(1)}px;stroke-width:${lsw}px" x="${(x+rad+2/eff).toFixed(1)}" y="${(y-rad*0.4).toFixed(1)}">${esc(n.bus)}</text>`:""}${showMW&&r?`<text class="mw" style="font-size:${fsm.toFixed(1)}px;stroke-width:${lsw}px" x="${(x+rad+2/eff).toFixed(1)}" y="${(y+rad+fsm*0.55).toFixed(1)}">${f0(r.mw)}</text>`:""}${outGenBus===n.bus?`<text class="xmark" style="font-size:${(fs*1.4).toFixed(1)}px" x="${x.toFixed(1)}" y="${(y+rad+fs).toFixed(1)}">✕</text>`:""}</g>`;});
 s+="</svg>";
 return s;
}
function mapBlock(big,key){
 return `<div class="mapwrap" data-k="${key}">${mapSVG(big,key)}<div class="zbtns"><button type="button" data-z="in" aria-label="Zoom in">+</button><button type="button" data-z="out" aria-label="Zoom out">−</button><button type="button" class="fit" data-z="fit" aria-label="Fit the whole network">Fit</button></div>${ZM[key]&&ZM[key].s>1.001?"":`<span class="zhint">${matchMedia("(pointer:coarse)").matches?"Pinch or + to zoom":"Ctrl + scroll or + to zoom"}</span>`}</div>`;
}
function redrawMap(key){
 const wrap=document.querySelector('.mapwrap[data-k="'+key+'"]');if(!wrap)return;
 const big=key!=="overview";wrap.outerHTML=mapBlock(big,key);
 const nw=document.querySelector('.mapwrap[data-k="'+key+'"]');wireMap(nw);
}
function zoomTo(key,s,cx,cy){const z=zstate(key);z.s=Math.min(Math.max(s,1),8);if(cx!=null){z.cx=cx;z.cy=cy;}redrawMap(key);}
function legendHTML(){
 const tail=`<span><i class="sq" style="background:var(--nl)"></i>square: generator bus</span><span><i class="ln"></i>binding element (moving dashes show flow)</span><span><i class="ld"></i>✕ outage causing it</span><span>dashed line: transformer</span>`;
 if(mode==="proj")return `${["fit","tight","no"].map(k=>`<span><i style="background:${PC[k]}"></i>${esc(PN[k])}</span>`).join("")}<span><i style="background:transparent;border:2px solid var(--vw)"></i>pulsing ring: does not fit</span>`+tail;
 const lab=["< 25 MW","25–100 MW","100–250 MW","250–500 MW","≥ 500 MW"];
 return `Capability: ${lab.map((l,i)=>`<span><i style="background:${CV[i]};border:1px solid var(--cs)"></i>${l}</span>`).join("")}<span><i style="background:transparent;border:2px solid var(--vw)"></i>pulsing ring: 5 lowest</span>`+tail;
}
function legend(){return `<div class="legend">${legendHTML()}</div>`;}
function counter(){const n=S.rows.filter(r=>r.mw!=null&&r.mw>=proj).length;return `${n} of ${S.rows.length} buses can take ${f0(proj)} MW`;}
function mctl(){
 const mx=Math.max(100,Math.ceil(S.settings.pmax/100)*100);
 return `<div class="mctl"><div class="seg" role="group" aria-label="Map mode"><button type="button" data-m="cap" aria-pressed="${mode==="cap"}">Capability</button><button type="button" data-m="proj" aria-pressed="${mode==="proj"}">My project</button></div>
 <input class="bfind" type="search" placeholder="Find bus" aria-label="Find a bus by number" list="buslist" enterkeyhint="go">
 <span class="slw"${mode==="proj"?"":" hidden"}><label>Project size <input type="range" class="psl" min="10" max="${mx}" step="10" value="${proj}" aria-label="Project size in MW"></label> <b class="pv">${f0(proj)} MW</b> <span class="pc">${esc(counter())}</span></span></div>`;
}
/* Slider and mode changes recolor in place (smooth fill transition, no re-draw). */
function recolor(){
 const byBus={};S.rows.forEach(r=>byBus[r.bus]=r);const low=lowest5();
 document.querySelectorAll("svg.netmap g.bus").forEach(g=>{const r=byBus[g.dataset.bus];
  g.querySelector(".node").setAttribute("fill",nodeFill(r));g.classList.toggle("hl",haloOn(r,low));});
 document.querySelectorAll(".legend.map").forEach(l=>l.innerHTML=legendHTML());
 document.querySelectorAll(".pv").forEach(e=>e.textContent=f0(proj)+" MW");
 document.querySelectorAll(".pc").forEach(e=>e.textContent=counter());
 document.querySelectorAll(".psl").forEach(e=>{if(+e.value!==proj)e.value=proj;});
 document.querySelectorAll(".seg button").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.m===mode)));
 document.querySelectorAll(".slw").forEach(e=>e.hidden=mode!=="proj");
}
let dragMoved=false;
function wireMap(root){
 const key=root.dataset.k, svg=root.querySelector("svg.netmap");
 root.querySelectorAll("g.bus").forEach(g=>{const go=()=>{if(dragMoved){dragMoved=false;return;}select(g.dataset.bus);};g.onclick=go;g.onkeydown=e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();select(g.dataset.bus);}};});
 root.querySelectorAll(".zbtns button").forEach(bt=>bt.onclick=()=>{const z=zstate(key);
  if(bt.dataset.z==="in")zoomTo(key,z.s*1.6);else if(bt.dataset.z==="out")zoomTo(key,z.s/1.6);else zoomTo(key,1,MW_/2,MH_()/2);});
 if(!svg)return;
 const pts=new Map();let start=null;
 const toUnits=(dxPx)=>dxPx*(MW_/zstate(key).s)/svg.getBoundingClientRect().width;
 svg.addEventListener("pointerdown",e=>{pts.set(e.pointerId,{x:e.clientX,y:e.clientY});const z=zstate(key);
  start={z:{...z},pts:new Map([...pts].map(([k,v])=>[k,{...v}])),moved:false};});
 svg.addEventListener("pointermove",e=>{if(!pts.has(e.pointerId)||!start)return;pts.set(e.pointerId,{x:e.clientX,y:e.clientY});const z=zstate(key);
  if(pts.size===1&&start.z.s>1.001){const p0=start.pts.get(e.pointerId);if(!p0)return;const dx=e.clientX-p0.x,dy=e.clientY-p0.y;
   if(!start.moved&&Math.abs(dx)+Math.abs(dy)>5){start.moved=true;svg.classList.add("dragging");try{svg.setPointerCapture(e.pointerId);}catch(_){}}
   if(!start.moved)return;
   z.cx=start.z.cx-toUnits(dx);z.cy=start.z.cy-toUnits(dy);const v=vbox(z);svg.setAttribute("viewBox",v.map(n=>n.toFixed(1)).join(" "));}
  else if(pts.size===2&&start.pts.size===2){const [a,b]=[...pts.values()],[a0,b0]=[...start.pts.values()];
   const d=Math.hypot(a.x-b.x,a.y-b.y),d0=Math.hypot(a0.x-b0.x,a0.y-b0.y)||1;start.moved=true;
   const ns=Math.min(Math.max(start.z.s*d/d0,1),8);if(Math.abs(ns-z.s)>0.08){const r=svg.getBoundingClientRect(),mx=((a.x+b.x)/2-r.left)/r.width,my=((a.y+b.y)/2-r.top)/r.height;
    const [vx,vy,vw,vh]=vbox(z);zoomTo(key,ns,vx+mx*vw,vy+my*vh);}}});
 const end=e=>{if(!pts.has(e.pointerId))return;pts.delete(e.pointerId);if(start&&start.moved){dragMoved=true;setTimeout(()=>{dragMoved=false;},350);}
  svg.classList.remove("dragging");if(!pts.size)start=null;};
 svg.addEventListener("pointerup",end);svg.addEventListener("pointercancel",end);
 svg.addEventListener("wheel",e=>{if(!e.ctrlKey&&!e.metaKey)return;e.preventDefault();const z=zstate(key),r=svg.getBoundingClientRect(),[vx,vy,vw,vh]=vbox(z);
  zoomTo(key,z.s*(e.deltaY<0?1.25:0.8),vx+(e.clientX-r.left)/r.width*vw,vy+(e.clientY-r.top)/r.height*vh);},{passive:false});
}
function findBus(label){
 const lbl=String(label).trim();if(!lbl)return false;
 if(!S.rows.some(r=>r.bus===lbl)&&!D.map.nodes.some(n=>n.bus===lbl))return false;
 const p=busPos()[lbl];
 ["overview","map"].forEach(k=>{const z=zstate(k);if(p){z.s=Math.max(z.s,2.5);z.cx=p[0];z.cy=p[1];}});
 select(lbl);return true;
}
function selbar(){
 if(sel==null)return "";const r=S.rows.find(x=>x.bus===sel);
 if(!r)return `<div class="selbar" aria-live="polite"><b>Bus ${esc(sel)}</b> · not screened in this run <a href="#" class="todet">Details ↓</a></div>`;
 const b=r.b,t=typ(r);
 return `<div class="selbar" aria-live="polite"><b>Bus ${esc(r.bus)}: ${f0(r.mw)} MW</b> · ${esc(TYPN[t])}${b?`: ${esc(b.el.replace(/ \(pre-existing, worsened\)/," *"))}${b.oid?` after ${esc(b.cond.replace(/^Outage of /,"outage of "))}`:" (base case)"}`:""}${r.nx!=null?` · If upgraded <b>${f0(r.nx)} MW</b>`:""} <a href="#" class="todet">Details ↓</a></div>`;
}
function wireCtl(){
 document.querySelectorAll(".bfind").forEach(inp=>{const go=()=>{if(window._finding)return;window._finding=true;setTimeout(()=>window._finding=false,0);if(!findBus(inp.value)){inp.setCustomValidity("Bus not found");inp.reportValidity();setTimeout(()=>inp.setCustomValidity(""),1500);}};
  inp.onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();go();}};inp.onchange=go;});
 document.querySelectorAll(".todet").forEach(a=>a.onclick=e=>{e.preventDefault();const v=a.closest(".view"),d=v&&v.querySelector(".det");if(d)d.scrollIntoView({behavior:"smooth",block:"start"});});
 document.querySelectorAll(".seg button").forEach(b=>b.onclick=()=>{mode=b.dataset.m;recolor();});
 document.querySelectorAll(".psl").forEach(sl=>sl.oninput=e=>{proj=+e.target.value;recolor();});
}

/* ---------- details ---------- */
function details(){
 const r=S.rows.find(x=>x.bus===sel);
 if(!r)return `<h2>Bus details</h2><p class="empty">Select a bus on the map, in the rankings or in the table.</p>`;
 const t=typ(r), b=r.b;
 let h=`<h3>Bus ${esc(r.bus)}</h3><div class="dgrid">
 <div><span>Injection capability</span><b>${f0(r.mw)} MW</b></div>
 <div><span>Limit type</span><b><span class="pill ${t}">${TYPN[t]}</span></b></div>
 <div><span>Plant reactive power</span><b>${r.q==null?"–":Number(r.q).toFixed(1)+" Mvar"}${r.ql?" (at limit)":""}</b></div>
 <div><span>Status</span><b style="font-weight:500">${esc(r.status)}</b></div></div>`;
 if(b){h+=`<p class="why"><b>${esc(KIND[b.kind]||b.kind)}</b> on <b>${esc(b.el)}</b>${b.oid?` after the <b>${esc(b.cond.replace(/^Outage of /,"outage of "))}</b>`:" in the <b>base case</b>"}: ${fv(b.val,b.kind)} against a limit of ${fv(b.lim,b.kind)}${b.rt&&b.rt!=="rating"?" of "+esc(b.rt):""}, just above ${f0(r.mw)} MW.</p>`;
  if(r.nx!=null){const nb=r.nb;h+=`<p class="why"><span class="pill th">If upgraded</span> With <b>${esc(b.el.replace(/ \(pre-existing, worsened\)/,""))}</b> upgraded, capability rises to <b>${f0(r.nx)} MW</b> (+${f0(r.nx-r.mw)} MW)${nb?`, where <b>${esc(nb.el)}</b> limits next (${esc(nb.cond.replace(/^Outage of /,"outage of "))})`:""}${r.nn?". "+esc(r.nn):""}.</p>`;}
  else if(r.nn){h+=`<p class="why"><span class="pill nl">If upgraded</span> ${esc(r.nn)}.</p>`;}
  if(r.nall>1){h+=`<details><summary>All ${r.nall} violations at the limit</summary><div class="tw"><table><thead><tr><th>Type</th><th>Element</th><th>Condition</th><th class="n">Value</th><th class="n">Limit</th></tr></thead><tbody>${r.all.map(v=>`<tr><td>${esc(KIND[v.kind]||v.kind)}</td><td>${esc(v.el)}</td><td>${esc(v.cond)}</td><td class="n">${fv(v.val,v.kind)}</td><td class="n">${fv(v.lim,v.kind)}</td></tr>`).join("")}</tbody></table></div>${r.nall>r.all.length?`<p class="note">First ${r.all.length} shown; all are in the JSON output.</p>`:""}</details>`;}}
 if(r.df&&r.df.length){h+=`<p class="why" style="margin-top:10px"><b>Branches this plant loads most</b> (MW per 100 MW injected, base case / worst outage)</p><ul class="plain dfl">${r.df.slice(0,3).map(d=>`<li><span>${esc(d.el)}</span><b>${fdf(d.b)}${d.n!=null?" / "+fdf(d.n):""}</b></li>`).join("")}</ul><p class="why"><a href="#sens" class="tosens">All sensitivities →</a></p>`;}
 if(r.lin!=null&&!String(r.status).startsWith("Linear"))h+=`<p class="note">Linear (DC) thermal estimate: ${f0(r.lin)} MW. The AC result above decides; the estimate ignores voltage limits.</p>`;
 if(r.warn.length)h+=`<p class="why">${r.warn.map(w=>`<span class="pill wk">Note</span> ${esc(w)}`).join("<br>")}</p>`;
 return h;
}

/* ---------- views ---------- */
const fdf=v=>v==null?"–":(v>0?"+":v<0?"−":"")+Math.abs(v).toFixed(1);
function vSens(){
 const r=S.rows.find(x=>x.bus===sel);
 const ctl=`<div class="mctl"><div class="seg" role="group" aria-label="Condition"><button type="button" data-df="n1" aria-pressed="${dfMode==="n1"}">Worst outage</button><button type="button" data-df="b" aria-pressed="${dfMode==="b"}">Base case</button></div><input class="bfind" type="search" placeholder="Find bus" list="buslist" aria-label="Find bus" enterkeyhint="go"></div>`;
 let rt=`<h2>Bus ${r?esc(r.bus):"–"}</h2>`;
 if(!r)rt+=`<p class="empty">Select a bus on the map.</p>`;
 else if(!r.df||!r.df.length)rt+=`<p class="empty">No branch carries more than 0.5 MW per 100 MW from this bus${S.linonly?"":" (or factors were not computed for this run)"}.</p>`;
 else rt+=`<p class="note">MW that appear on each branch for every 100 MW the plant at bus ${esc(r.bus)} injects, balanced by the same redispatch as the screen. A minus sign means the flow on that branch falls (or runs the other way).</p>
 <div class="tw"><table class="tbl sc" id="dft"><thead><tr><th>Branch</th><th class="n">Base case</th><th class="n">Worst outage</th><th>Outage</th></tr></thead><tbody>${r.df.map(d=>`<tr><td class="c-id" data-l="Branch">${esc(d.el)}</td><td class="n" data-l="Base case">${fdf(d.b)}</td><td class="n" data-l="Worst outage">${fdf(d.n)}</td><td data-l="Outage" class="why">${esc(d.oc||"–")}</td></tr>`).join("")}</tbody></table></div>${r.df.length>5?`<button type="button" class="showall" id="dfall">Show all ${r.df.length} branches</button>`:""}
 <p class="note">Linear (DC) estimate for bus ${esc(r.bus)}: <b>${f0(r.lin)} MW</b> (thermal only)${String(r.status).startsWith("Linear")?"":`; AC result: <b>${f0(r.mw)} MW</b>`}.</p>`;
 return `<div class="ov"><div class="panel"><h2 id="h-sens">Sensitivities</h2><p class="note">Line width shows how much of a new plant's output each branch carries (distribution factors). ${dfMode==="n1"?"Worst outage: the largest share on each branch after any single branch outage; the ✕ marks the outage for the top branch.":"Base case: all elements in service."} Select a bus to see its factors.</p>${ctl}${mapBlock(true,"sens")}<div class="legend"><span><i class="lsw"></i>thicker: larger MW share</span><span><i class="ld"></i>✕ outage (worst-outage view)</span><span>dashed line: transformer</span></div></div><div class="panel det">${rt}</div></div>`;
}
function clusterCard(c,i){
 const pl=Object.keys(c.plants), mx=Math.max(1,...pl.map(k=>Math.max(c.plants[k]||0,c.solo[k]||0,c.shares[k]||0)));
 const v=c.vreq, b=c.b;
 return `<div class="panel ccard${i===selC?" on":""}" data-c="${i}" tabindex="0" role="button" aria-pressed="${i===selC}">
 <div class="chead"><h3>${esc(c.name)}</h3><span class="pill ${c.fits?"ok":"vw"}">${c.fits?"Fits as requested":"Does not fit as requested"}</span></div>
 <p class="why">Requested <b>${f0(c.req)} MW</b>: ${pl.map(k=>`bus ${esc(k)} ${f0(c.plants[k])} MW`).join(" + ")}.${!c.fits&&v?` First limit at that size: <b>${esc(v.el)}</b> (${esc(v.cond.replace(/^Outage of /,"outage of "))}).`:""}</p>
 <p class="why">Largest total at the same size ratio: <b>${f0(c.cap)} MW</b> (${pl.map(k=>`bus ${esc(k)} ${f0(c.shares[k])}`).join(" + ")})${b?`, limited by <b>${esc(b.el)}</b> ${b.oid?`after the ${esc(b.cond.replace(/^Outage of /,"outage of "))}`:"in the base case"}`:`. ${esc(c.status)}`}.</p>
 <div class="cbars">${pl.map(k=>`<span class="nm">Bus ${esc(k)}</span><div class="cb"><div class="cs" style="width:${((c.solo[k]||0)/mx*100).toFixed(1)}%"></div><div class="cr" style="left:${((c.plants[k]||0)/mx*100).toFixed(1)}%"></div><div class="cc" style="width:${((c.shares[k]||0)/mx*100).toFixed(1)}%"></div></div><span class="n">${c.solo[k]!=null?f0(c.solo[k])+" alone · ":""}${f0(c.shares[k])} together</span>`).join("")}</div>
 ${c.shared.length?`<details${i===selC?" open":""}><summary>Branches both plants load (MW per 100 MW each)</summary><div class="tw"><table class="tbl sc"><thead><tr><th>Branch</th>${pl.map(k=>`<th class="n">Bus ${esc(k)}</th>`).join("")}</tr></thead><tbody>${c.shared.map(x=>`<tr><td class="c-id" data-l="Branch">${esc(x.el)}${x.bind?' <span class="pill th">binding</span>':""}</td>${pl.map(k=>`<td class="n" data-l="Bus ${esc(k)}">${fdf(x.f[k])}</td>`).join("")}</tr>`).join("")}</tbody></table></div><p class="note">${esc(c.shared[0].cond)}.</p></details>`:""}
 ${c.warn.length?`<p class="why">${c.warn.map(w=>`<span class="pill wk">Note</span> ${esc(w)}`).join("<br>")}</p>`:""}</div>`;
}
function vClus(){
 const L=S.clusters||[];
 return `<div class="ov"><div class="panel"><h2 id="h-clus">Clusters</h2><p class="note">Plants at several buses screened together, as in an interconnection cluster study. Nearby plants share lines, so together they can fit less than each does alone. Rings mark the selected cluster's buses; the red line is its binding element and thick lines are branches both plants load.</p>${mapBlock(true,"clus")}<div class="legend"><span><i style="background:transparent;border:2px solid var(--th)"></i>cluster plant</span><span><i class="ln"></i>binding element</span><span><i class="lsw"></i>branch both plants load</span><span><i class="ld"></i>✕ outage causing it</span></div>
 <div class="legend"><span><i class="sq" style="background:var(--nl)"></i>capability alone</span><span><i class="sq" style="background:var(--th)"></i>share together</span><span><i style="background:transparent;border-left:3px solid var(--fg);border-radius:0;width:4px"></i>requested size</span></div></div>
 <div>${L.map(clusterCard).join("")}</div></div>`;
}
function vOverview(){
 const ban=S.linonly?`<p class="lbanner"><b>Linear estimates only.</b> This run used the fast linear (DC) pass: thermal limits only, no voltage checks and no AC confirmation. Re-run the promising buses without --linear-only.</p>`:"";
 const lows=[...S.rows].filter(r=>r.mw!=null).sort((a,b)=>a.mw-b.mw).slice(0,8);
 return `${ban}<div class="ov"><div class="panel"><h2 id="h-overview">Network map</h2><p class="note">Each bus is colored by the MW a new plant there could inject before a thermal or voltage limit is reached (base case or any single outage). Select a bus for details.</p>${mctl()}${mapBlock(false,"overview")}${selbar()}<div class="legend map">${legendHTML()}</div></div>
 <div><div class="panel det" id="det-o">${details()}</div><div class="panel"><h2>Lowest capability</h2>${miniTable(lows)}</div></div></div>`;
}
function miniTable(rows){
 return `<div class="tw"><table><thead><tr><th>Bus</th><th class="n">MW</th><th>Binding</th></tr></thead><tbody>${rows.map(r=>`<tr class="click${r.bus===sel?" sel":""}" data-bus="${esc(r.bus)}" tabindex="0"><td>${esc(r.bus)}</td><td class="n">${f0(r.mw)}</td><td>${r.b?esc(r.b.el.replace(/ \(pre-existing, worsened\)/," *")):"–"}</td></tr>`).join("")}</tbody></table></div>${rows.some(r=>r.b&&r.b.el.includes("pre-existing"))?`<p class="note">* pre-existing violation, worsened beyond tolerance</p>`:""}`;
}
function vMap(){return `<div class="ov"><div class="panel"><h2 id="h-map">Network map</h2><p class="note">${esc(D.map.note)} Labels under each bus give the capability in MW (zoom in on small screens).</p>${mctl()}${mapBlock(true,"map")}${selbar()}<div class="legend map">${legendHTML()}</div></div><div class="panel det">${details()}</div></div>`;}
function vRank(){
 const r=[...S.rows].sort((a,b)=>(b.mw??-1)-(a.mw??-1)), mx=Math.max(1,...r.map(x=>Math.max(x.mw||0,x.nx||0)));
 return `<div class="panel"><h2 id="h-rank">Capability by bus</h2><p class="note">Sorted from highest to lowest. Bar color shows what limits each bus. Select a bar for details.</p>
 <div class="legend" style="margin:0 0 10px"><span><i class="sq" style="background:var(--th)"></i>thermal limit</span><span><i class="sq" style="background:var(--vo)"></i>voltage limit</span><span><i class="sq" style="background:var(--nl)"></i>no network limit found</span>${S.rows.some(x=>typ(x)==="nc")?`<span><i class="sq" style="background:var(--vw)"></i>load flow did not converge (voltage collapse likely)</span>`:""}<span><i class="sq" style="background:repeating-linear-gradient(45deg,var(--th) 0 3px,transparent 3px 6px)"></i>hatched: capability if the binding branch is upgraded (→ MW)</span></div>
 <div class="bars">${r.map(x=>{const t=typ(x);return `<span class="nm">Bus ${esc(x.bus)}</span><div class="tr" data-bus="${esc(x.bus)}" title="${esc(TYPN[t])}${x.nx!=null?" · if upgraded: "+f0(x.nx)+" MW":""}">${x.nx!=null?`<div class="gh" style="width:${(Math.min(x.nx,mx)/mx*100).toFixed(1)}%"></div>`:""}<div class="br ${t}" style="width:${((x.mw||0)/mx*100).toFixed(1)}%"></div></div><span class="n">${f0(x.mw)} MW${x.nx!=null?` <span class="nxv">→ ${f0(x.nx)}</span>`:""}</span>`}).join("")}</div></div>`;
}
function vTable(){
 const cols=[["bus","Bus",0],["mw","Capability (MW)",1],["type","Limit",0],["el","Binding element",0],["cond","Condition",0],["val","Value",1],["lim","Limit value",1],["nx","If upgraded (MW)",1],["q","Q (Mvar)",1]];
 return `<div class="panel"><h2 id="h-table">Results table</h2><div class="tools"><input type="search" id="q" placeholder="Filter by bus or element" value="${esc(q)}" aria-label="Filter results"><span class="note" id="cnt"></span></div>
 <div class="tw"><table id="rt"><thead><tr>${cols.map(([k,t,n])=>`<th class="s${n?" n":""}${sortK===k?(sortD>0?" asc":" desc"):""}" data-k="${k}">${esc(t)}</th>`).join("")}</tr></thead><tbody id="rtb"></tbody></table></div></div>`;
}
function rowVal(r,k){const b=r.b||{};return {bus:isNaN(+r.bus)?r.bus:+r.bus,mw:r.mw,type:TYPN[typ(r)],el:b.el||"",cond:b.cond||"",val:b.val,lim:b.lim,nx:r.nx,q:r.q}[k];}
function fillTable(){
 const tb=$("rtb");if(!tb)return;
 const ql=q.trim().toLowerCase();
 let rows=S.rows.filter(r=>!ql||("bus "+r.bus+" "+(r.b?r.b.el+" "+r.b.cond:"")).toLowerCase().includes(ql));
 rows.sort((a,b)=>{const x=rowVal(a,sortK),y=rowVal(b,sortK);if(x==null)return 1;if(y==null)return -1;return (x>y?1:x<y?-1:0)*sortD;});
 tb.innerHTML=rows.map(r=>{const b=r.b;return `<tr class="click${r.bus===sel?" sel":""}" data-bus="${esc(r.bus)}" tabindex="0"><td>${esc(r.bus)}</td><td class="n">${f0(r.mw)}</td><td><span class="pill ${typ(r)}">${TYPN[typ(r)]}</span></td><td>${b?esc(b.el):"–"}</td><td>${b?esc(b.cond):"–"}</td><td class="n">${b?fv(b.val,b.kind):"–"}</td><td class="n">${b?fv(b.lim,b.kind):"–"}</td><td class="n">${r.nx==null?"–":f0(r.nx)}</td><td class="n">${r.q==null?"–":Number(r.q).toFixed(1)}</td></tr>`}).join("");
 $("cnt").textContent=rows.length+" of "+S.rows.length+" buses";
 wireRows(tb);
}
function vPre(){
 const p=S.pre;
 return `<div class="panel"><h2 id="h-pre">Pre-existing issues at 0 MW</h2><p class="note">These violations exist before any plant is added. ${S.policy==="worsen"?`Under the strict policy a plant is limited if it worsens one by more than ${S.criteria.tolpu} pu (voltage) or ${S.criteria.tolpct}% (loading).`:"Under the lenient policy they never limit a plant."} They usually point to a model, dispatch or rating issue to review before relying on the results.</p>
 ${(S.npre??0)>p.length?`<p class="note">The ${f0(p.length)} most severe of ${f0(S.npre)} are listed; all are in hostcap_results.json.</p>`:""}
 ${p.length?`<div class="tw"><table><thead><tr><th>Type</th><th>Element</th><th>Condition</th><th class="n">Value</th><th class="n">Limit</th></tr></thead><tbody>${p.map(v=>`<tr><td>${esc(KIND[v.kind]||v.kind)}</td><td>${esc(v.el)}</td><td>${esc(v.cond)}</td><td class="n">${fv(v.val,v.kind)}</td><td class="n">${fv(v.lim,v.kind)}</td></tr>`).join("")}</tbody></table></div>`:`<p class="empty">None.</p>`}</div>`;
}
function vOut(){
 return `<div class="panel"><h2 id="h-outages">Outages not studied (${S.skipped.length})</h2><p class="note">Branch outages that cut buses off from the rest of the system are skipped. ${S.settings.genout?"When the cut-off part holds only a generator, the generator outage studied covers it.":"Generator outages were turned off for this run."}</p>
 ${S.skipped.length?`<div class="tw"><table><thead><tr><th>Outage</th><th>Reason</th></tr></thead><tbody>${S.skipped.map(s=>`<tr><td>${esc(s.name)}</td><td>${esc(s.why)}</td></tr>`).join("")}</tbody></table></div>`:`<p class="empty">None.</p>`}</div>
 <div class="panel"><h2>Outages studied (${S.studied.length})</h2><ul class="plain">${S.studied.map(s=>`<li>${esc(s.name)}</li>`).join("")}</ul></div>`;
}
function vMethod(){
 const c=S.criteria, st=S.settings;
 return `<div class="panel"><h2 id="h-method">Method</h2><p class="disc">${esc(D.disclaimer)}</p>
 <ol class="plain"><li>A new plant is added at the bus.</li><li>${st.redispatch==="proportional"?"Existing synchronous generators are reduced in proportion to their output (never below their minimum) to balance it.":"The slack source absorbs the added output."}</li>
 <li>AC load flow${st.qlim?", with every generator's reactive power limits enforced,":""} is run for the base case and every single line, transformer${S.settings.genout?" and generator":""} outage. A three-winding transformer trips as one element.${S.settings.genout?" A lost generator's output is picked up by the other units in proportion to their ${esc(D.pickup)}, up to their maximum; the slack source covers any rest. The slack generator is never redispatched or tripped.":""}</li><li>A bisection search finds the largest output with no new or worsened violation, then lower outputs are spot-checked. It starts near the linear (DC) estimate of the bus, which saves load flows; the AC checks alone decide the result.</li>${S.settings.next?"<li>If a line or transformer limits the bus, the search is repeated with that element treated as upgraded, to show the value of the upgrade.</li>":""}
 <li>Sensitivities are linear (DC) distribution factors: the MW on each branch per 100 MW injected at the bus, balanced by the same redispatch, in the base case and after each branch outage (generator outages use the base-case factors). They match AC load flows to within a few MW per 100 MW on the IEEE 39-bus system.</li>
 ${(S.clusters||[]).length?"<li>Clusters: all plants are added at their requested sizes at once and checked in the base case and every outage. If they do not fit, all plants are reduced together at the same size ratio to the largest total that fits.</li>":""}</ol></div>
 <div class="panel"><h2>Criteria and settings</h2><dl class="kv">
 <dt>Criteria profile</dt><dd>${esc(c.profile)}</dd>
 <dt>Voltage, base case</dt><dd>${(+c.vn[0]).toFixed(2)}–${(+c.vn[1]).toFixed(2)} pu</dd><dt>Voltage, after an outage</dt><dd>${(+c.vc[0]).toFixed(2)}–${(+c.vc[1]).toFixed(2)} pu</dd>
 <dt>Thermal, base case</dt><dd>${c.tn}% of normal rating</dd><dt>Thermal, after an outage</dt><dd>${S.psse?`${c.tcp}% of RATE${esc(S.rating)} (PSS/E); where that rating is 0, ${c.tc}% of RATEA`:`${c.tc}% of normal rating (emergency rating = ${c.erat}% of normal)`}</dd>
 <dt>Voltage bands / bus overrides</dt><dd>${c.bands} / ${c.overrides}</dd><dt>Monitored buses</dt><dd>${c.minkv>0?"≥ "+c.minkv+" kV":"all"}</dd>
 <dt>Pre-existing policy</dt><dd>${S.policy==="worsen"?`strict: may not worsen by more than ${c.tolpu} pu / ${c.tolpct}%`:"lenient: ignored"}</dd>
 <dt>Reactive power</dt><dd>${st.reactive==="voltage"?`plant holds its pre-project bus voltage within ±${st.pf} power factor; at the limit Q is held and voltage floats`:"unity power factor"}</dd>
 <dt>Search</dt><dd>0 to ${f0(st.pmax)} MW, tolerance ${st.tol} MW${st.headroom!=null?`; redispatch headroom ${f0(st.headroom)} MW`:""}</dd></dl>
 <p class="note">Default criteria are common screening values, not the criteria of any ISO, RTO or utility. NERC TPL-001 leaves specific limits to each Transmission Planner and Planning Coordinator.</p></div>
 ${D.notes.length?`<div class="panel"><h2>Model import notes</h2><ul class="plain">${D.notes.map(n=>`<li>${esc(n)}</li>`).join("")}</ul></div>`:""}
 <div class="panel"><h2>Limitations</h2><ul class="plain">
 <li>The reactive range is applied at the point of interconnection bus; the plant's step-up transformer and collector system are not modeled.</li>
 <li>Branch outages that island buses with load are not studied in this version. Generator pickup is a steady-state approximation of governor response.</li>
 <li>One plant at a time, or plants screened together as the clusters you define. Double outages, stability, short-circuit strength and ISO-specific deliverability methods are out of scope.</li>
 <li>The reported value is feasible; the true limit lies less than two tolerance steps above it.</li></ul></div>`;
}

/* ---------- wiring ---------- */
function wireRows(root){root.querySelectorAll("tr.click,.bars .tr").forEach(t=>{const go=()=>select(t.dataset.bus);t.onclick=go;t.onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();go();}};});}
function render(){
 cards();nav();
 $("v-overview").innerHTML=vOverview();$("v-map").innerHTML=vMap();$("v-rank").innerHTML=vRank();
 if($("v-sens"))$("v-sens").innerHTML=vSens();if($("v-clus"))$("v-clus").innerHTML=vClus();
 $("v-table").innerHTML=vTable();$("v-pre").innerHTML=vPre();$("v-outages").innerHTML=vOut();$("v-method").innerHTML=vMethod();
 document.querySelectorAll(".mapwrap").forEach(wireMap);wireCtl();wireRows(document);fillTable();
 const qi=$("q");if(qi)qi.oninput=e=>{q=e.target.value;fillTable();};
 document.querySelectorAll("[data-df]").forEach(b=>b.onclick=()=>{dfMode=b.dataset.df;render();show("sens");});
 document.querySelectorAll(".ccard").forEach(c=>{const go=()=>{if(selC===+c.dataset.c)return;selC=+c.dataset.c;$("v-clus").innerHTML=vClus();render();show("clus");};c.onclick=e=>{if(e.target.closest("details"))return;go();};c.onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();go();}};});
 const da=$("dfall");if(da)da.onclick=()=>{$("dft").classList.add("all");da.remove();};
 document.querySelectorAll(".tosens").forEach(a=>a.onclick=e=>{e.preventDefault();show("sens");window.scrollTo(0,0);});
 wireSensFind();
 document.querySelectorAll("#rt th.s").forEach(th=>th.onclick=()=>{const k=th.dataset.k;sortD=sortK===k?-sortD:(k==="mw"||k==="val"||k==="q"||k==="nx"?-1:1);sortK=k;render();});
}
function wireSensFind(){const inp=document.querySelector("#v-sens .bfind");if(!inp)return;const go=()=>{if(window._finding)return;window._finding=true;setTimeout(()=>window._finding=false,0);const v=inp.value.trim();if(!v)return;const n=D.map.nodes.find(x=>x.bus.toLowerCase()===v.toLowerCase());if(!n){inp.setCustomValidity("No bus "+v);inp.reportValidity();return;}inp.setCustomValidity("");select(n.bus);};inp.onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();go();}};inp.onchange=go;}
function select(bus){sel=bus;const cur=(document.querySelector(".view.on")||{}).id;render();if(cur)show(cur.slice(2));}
function csv(){
 const h=["bus","capability_mw","limit_type","binding_type","binding_element","binding_condition","binding_value","binding_limit","binding_rating","flow_from_bus","next_limit_mw","next_binding_element","next_binding_condition","next_note","plant_q_mvar","linear_estimate_mw","top_branch_1","top_branch_1_mw_per_100","top_branch_2","top_branch_2_mw_per_100","top_branch_3","top_branch_3_mw_per_100","status","warnings"];
 const cell=x=>{let v=x==null?"":String(x);
  /* A text cell starting with = + - @ could run as a spreadsheet formula; numbers stay numbers. */
  if(typeof x!=="number"&&/^[=+\-@]/.test(v)&&!/^[-+]?\d+(\.\d+)?$/.test(v))v="'"+v;
  return /[",\n]/.test(v)?'"'+v.replace(/"/g,'""')+'"':v;};
 const rows=S.rows.map(r=>{const b=r.b||{},d=r.df||[],t=k=>d[k]?[d[k].el,d[k].n!=null&&Math.abs(d[k].n)>Math.abs(d[k].b)?d[k].n:d[k].b]:["",null];return [r.bus,r.mw,TYPN[typ(r)],b.kind,b.el,b.cond,b.val,b.lim,b.rt,b.ff,r.nx,r.nb?r.nb.el:"",r.nb?r.nb.cond:"",r.nn,r.q,r.lin,...t(0),...t(1),...t(2),r.status,r.warn.join(" | ")].map(cell).join(",");});
 const blob=new Blob([h.join(",")+"\n"+rows.join("\n")+"\n"],{type:"text/csv"});
 const a=document.createElement("a");a.href=URL.createObjectURL(blob);a.download="hostcap_results.csv";document.body.appendChild(a);a.click();setTimeout(()=>{URL.revokeObjectURL(a.href);a.remove();},0);
}
shell();
(function(){const dl=document.createElement("datalist");dl.id="buslist";dl.innerHTML=D.map.nodes.map(n=>`<option value="${esc(n.bus)}">`).join("");document.body.appendChild(dl);})();
function setTheme(t,save){
 if(t==="light"||t==="dark")document.documentElement.setAttribute("data-theme",t);else document.documentElement.removeAttribute("data-theme");
 document.querySelectorAll(".theme button").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.theme===t)));
 if(save){try{if(t==="auto")localStorage.removeItem("hcs-theme");else localStorage.setItem("hcs-theme",t);}catch(e){}}
}
(function(){let t="auto";try{t=localStorage.getItem("hcs-theme")||"auto";}catch(e){}setTheme(t,false);
 document.querySelectorAll(".theme button").forEach(b=>b.onclick=()=>setTheme(b.dataset.theme,true));})();
let rsz=0,lastW=window.innerWidth;window.addEventListener("resize",()=>{if(Math.abs(window.innerWidth-lastW)<2)return;lastW=window.innerWidth;clearTimeout(rsz);rsz=setTimeout(()=>{["overview","map","sens","clus"].forEach(redrawMap);},150);});
$("csv").onclick=csv;$("prt").onclick=()=>window.print();
$("ftoggle").onclick=e=>{const t=document.querySelector(".dtop");t.classList.toggle("open");e.currentTarget.setAttribute("aria-expanded",String(t.classList.contains("open")));};
$("setsel").onchange=e=>{S=D.sets[+e.target.value];const cur=(document.querySelector(".view.on")||{}).id;shell();render();show(cur?cur.slice(2):"overview");};
const lo=[...S.rows].filter(r=>r.mw!=null).sort((a,b)=>a.mw-b.mw)[0];sel=lo?lo.bus:null;
document.body.classList.add("intro");
render();
setTimeout(()=>document.body.classList.remove("intro"),2200);
const h=location.hash.slice(1);show(VIEWS.some(v=>v[0]===h)?h:"overview");
window.addEventListener("hashchange",()=>{const k=location.hash.slice(1);if(VIEWS.some(v=>v[0]===k)&&!(document.getElementById("v-"+k)||{}).classList?.contains("on")){show(k);window.scrollTo(0,0);}});
})();
</script>
</body></html>
"""
