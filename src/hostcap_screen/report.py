"""CSV, JSON, and HTML outputs."""

from __future__ import annotations

import csv
import html
import json
import math
from datetime import datetime, timezone
from pathlib import Path

from . import __doi__, __version__

DISCLAIMER = (
    "Screening-level results only. HostCap-Screen does not replace a "
    "transmission provider's interconnection studies. Results depend on the "
    "network model, dispatch, and criteria shown in this report."
)


def _fmt(x, nd=3):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return ""
    return f"{x:.{nd}f}"


def factor_rows(screener, label: str) -> list[dict]:
    """Linear distribution factors of one bus: branches ranked by the largest
    share of the plant's MW they carry (base case or worst single outage)."""
    L = (getattr(screener, "linear", {}) or {}).get(str(label))
    if not L:
        return []
    out = []
    for t in L["top"]:
        kind, i = t["el"]
        st = t["n1_state"]
        out.append({"element": screener._elname(kind, i), "element_id": f"{kind}:{i}",
                    "base_mw_per_100": round(100 * t["base"], 1),
                    "n1_mw_per_100": round(100 * t["n1"], 1) if st is not None else None,
                    "n1_outage": screener.state_name(st) if st is not None else "",
                    "n1_outage_id": screener._oid(st) if st is not None else ""})
    return out


def results_rows(results, screener=None) -> list[dict]:
    rows = []
    for r in results:
        b = r.binding
        rows.append({
            "bus": r.bus,
            "capability_mw": round(r.capability_mw, 3),
            "status": r.status,
            "binding_type": b.kind if b else "",
            "binding_element": b.element if b else "",
            "binding_condition": b.condition if b else "",
            "binding_value": _fmt(b.value) if b else "",
            "binding_limit": _fmt(b.limit) if b else "",
            "next_limit_mw": "" if r.next_mw is None else round(r.next_mw, 3),
            "next_binding_element": r.next_binding.element if r.next_binding else "",
            "next_binding_condition": r.next_binding.condition if r.next_binding else "",
            "next_note": r.next_note,
            "plant_q_mvar": _fmt(r.plant_q_mvar, 2),
            "plant_at_q_limit": r.plant_q_limited,
            "warnings": " | ".join(r.warnings),
        })
        rows[-1]["binding_rating"] = b.rating if b else ""
        lin = (getattr(screener, "linear", {}) or {}).get(str(r.bus)) if screener is not None else None
        rows[-1]["linear_estimate_mw"] = round(lin["est"], 1) if lin else ""
        top = factor_rows(screener, r.bus)[:3] if screener is not None else []
        rows[-1]["top_branches_mw_per_100"] = " | ".join(
            f"{t['element']}: {t['base_mw_per_100']:+.1f}" + (f" ({t['n1_mw_per_100']:+.1f} after {t['n1_outage']})"
                                                             if t["n1_mw_per_100"] is not None else "") for t in top)
    return rows


def cluster_rows(clusters) -> list[dict]:
    rows = []
    for c in clusters or []:
        b = c.binding
        v = c.violations_at_request[0] if c.violations_at_request else None
        rows.append({
            "cluster": c.name,
            "plants": " + ".join(f"bus {k} {mw:g} MW" for k, mw in c.plants.items()),
            "requested_mw": round(c.requested_mw, 1),
            "fits_as_requested": c.fits,
            "first_violation_at_request": (f"{v.element}, {v.condition}" if v else ""),
            "largest_total_mw": round(c.capability_mw, 1),
            "shares_mw": " + ".join(f"bus {k} {mw:.0f}" for k, mw in c.shares.items()),
            "binding_element": b.element if b else "",
            "binding_condition": b.condition if b else "",
            "status": c.status,
            "solo_capability_mw": " | ".join(f"bus {k} {mw:.0f}" for k, mw in c.solo.items()),
            "warnings": " | ".join(c.warnings),
        })
    return rows


def write_clusters_csv(clusters, path) -> None:
    rows = cluster_rows(clusters)
    if not rows:
        return
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def write_factors_csv(results, screener, path) -> None:
    rows = []
    for r in results:
        for t in factor_rows(screener, r.bus):
            rows.append({"bus": r.bus, **t})
    if not rows:
        return
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def metadata(screener) -> dict:
    return {
        "tool": "HostCap-Screen",
        "version": __version__,
        "run_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "case": screener.base.get("hostcap_case", "unknown"),
        "redispatch": screener.redispatch,
        "reactive_mode": screener.reactive,
        "power_factor_limit": screener.pf_limit,
        "search_max_mw": screener.pmax,
        "generator_outages": screener.include_gen_outages,
        "generator_q_limits_enforced": bool(getattr(screener, "enforce_q", False)),
        "next_limit_search": screener.next_limit,
        "tolerance_mw": screener.tol,
        "redispatch_headroom_mw": None if math.isinf(screener.headroom) else screener.headroom,
        "contingency_rating": screener.crit.contingency_rating,
        "contingencies_studied": [screener.state_name(s) for s in screener.contingencies],
        "contingencies_skipped": [{"outage": n, "reason": why} for n, why in screener.skipped],
        "criteria": screener.crit.to_dict(),
        "preexisting_violations": [v.as_dict() for v in screener.preexisting],
        "model_notes": list(screener.base.get("hostcap_notes", []) or []),
        "pickup_basis": getattr(screener, "pickup_basis", ""),
        "disclaimer": DISCLAIMER,
    }


def write_csv(results, path, screener=None) -> None:
    rows = results_rows(results, screener)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def write_json(results, screener, path, clusters=None) -> None:
    out = {
        "metadata": metadata(screener),
        "results": [
            {**row, "violations_at_limit": [v.as_dict() for v in r.violations_at_limit],
             "distribution_factors": factor_rows(screener, r.bus)}
            for row, r in zip(results_rows(results, screener), results)
        ],
    }
    if clusters:
        out["clusters"] = [{**row, "plants": c.plants, "shares": c.shares, "solo": c.solo, "shared_branches": c.shared,
                            "violations_at_request": [v.as_dict() for v in c.violations_at_request[:20]],
                            "binding": c.binding.as_dict() if c.binding else None}
                           for row, c in zip(cluster_rows(clusters), clusters)]
    Path(path).write_text(json.dumps(out, indent=2, default=float), encoding="utf-8")


def write_html(results, screener, path, clusters=None) -> None:
    md = metadata(screener)
    e = html.escape
    crit = screener.crit
    rows = "".join(
        f"<tr><td>{e(r['bus'])}</td><td class='n'>{r['capability_mw']:.0f}</td><td>{e(r['binding_element'])}</td>"
        f"<td>{e(r['binding_condition'])}</td><td class='n'>{e(r['binding_value'])}</td>"
        f"<td class='n'>{e(r['binding_limit'])}</td><td class='n'>{e(str(r['next_limit_mw']))}</td><td>{e(r['status'])}</td><td>{e(r['warnings'] or r['next_note'])}</td></tr>"
        for r in results_rows(results, screener)
    )
    crow = "".join(
        f"<tr><td>{e(c['cluster'])}</td><td>{e(c['plants'])}</td><td>{'Yes' if c['fits_as_requested'] else 'No'}</td>"
        f"<td class='n'>{c['largest_total_mw']:.0f}</td><td>{e(c['shares_mw'])}</td><td>{e(c['binding_element'])}</td>"
        f"<td>{e(c['binding_condition'])}</td><td>{e(c['solo_capability_mw'])}</td></tr>" for c in cluster_rows(clusters))
    csec = (f"<h2>Clusters (plants screened together)</h2><div class='tw'><table><tr><th>Cluster</th><th>Plants requested</th>"
            f"<th>Fits as requested</th><th>Largest total (MW)</th><th>Shares (MW)</th><th>Binding element</th><th>Condition</th>"
            f"<th>Each alone (MW)</th></tr>{crow}</table></div>") if crow else ""
    skipped = "".join(f"<li>{e(s['outage'])}: {e(s['reason'])}</li>" for s in md["contingencies_skipped"]) or "<li>None</li>"
    worst = sorted(screener.preexisting, key=lambda v: -v.severity)[:500]
    pre = "".join(
        f"<li>{e(v.element)}, {e(v.condition)}: {v.value:.3f} vs limit {v.limit:.3f}</li>" for v in worst
    ) or "<li>None</li>"
    if len(screener.preexisting) > len(worst):
        pre += (f"<li>… the {len(worst)} most severe of {len(screener.preexisting):,} are listed; "
                "all are in hostcap_results.json.</li>")
    notes = "".join(f"<li>{e(n)}</li>" for n in (screener.base.get("hostcap_notes", []) or [])) or "<li>None</li>"
    doc = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>HostCap-Screen report</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;color:#1d2939;margin:24px;max-width:1200px;line-height:1.45}}
h1{{border-bottom:3px solid #0a9396;padding-bottom:6px}} h2{{color:#1d2939;font-size:18px;margin-top:26px}}
footer{{margin-top:28px;padding-top:10px;border-top:1px solid #e4e7ec;font-size:12px;color:#667085}}
.tw{{overflow-x:auto;-webkit-overflow-scrolling:touch}}
table{{border-collapse:collapse;width:100%;font-size:14px;min-width:760px}}
@media (max-width:600px){{body{{margin:12px}}h1{{font-size:22px}}}} th,td{{border-bottom:1px solid #e4e7ec;padding:6px 8px;text-align:left}}
th{{background:#f8f9fb;color:#1d2939;border-bottom:2px solid #0a9396}} td.n{{text-align:right;font-variant-numeric:tabular-nums}}
.note{{background:#f8f9fb;border-left:4px solid #0a9396;padding:10px 14px;font-size:14px}}
</style></head><body>
<h1>HostCap-Screen report</h1>
<p class="note">{e(DISCLAIMER)}</p>
<p><b>Case:</b> {e(str(md['case']))} &nbsp; <b>Version:</b> {e(md['version'])} &nbsp; <b>Run (UTC):</b> {e(md['run_utc'])}<br>
<b>Redispatch:</b> {e(md['redispatch'])} &nbsp; <b>Reactive mode:</b> {e(md['reactive_mode'])} (power factor limit {md['power_factor_limit']})
&nbsp; <b>Generator reactive limits:</b> {"enforced" if md['generator_q_limits_enforced'] else "not enforced"}
&nbsp; <b>Search:</b> 0 to {md['search_max_mw']:g} MW, tolerance {md['tolerance_mw']:g} MW</p>
<h2>Transmission injection capability</h2>
<div class="tw"><table><tr><th>Bus</th><th>Capability (MW)</th><th>Binding element</th><th>Condition</th><th>Value</th><th>Limit</th><th>If upgraded (MW)</th><th>Status</th><th>Notes</th></tr>{rows}</table></div>
{csec}
<h2>Criteria used</h2>
<p>Profile: {e(crit.profile_name)}<br>
Voltage, normal: {crit.v_min_normal}–{crit.v_max_normal} pu; after an outage: {crit.v_min_contingency}–{crit.v_max_contingency} pu<br>
Thermal: {crit.thermal_normal_pct}% of normal rating (base case); after an outage {crit.thermal_contingency_pct:g}% of RATE{e(crit.contingency_rating)} for PSS/E cases that carry it, otherwise {crit.thermal_limit_pct(True):g}% of the normal rating<br>
Pre-existing violations: policy "{e(crit.preexisting_policy)}", tolerance {crit.preexisting_tol_pu} pu / {crit.preexisting_tol_pct}%</p>
<h2>Model import notes</h2><ul>{notes}</ul>
<h2>Pre-existing violations at 0 MW</h2><ul>{pre}</ul>
<h2>Outages not studied</h2><ul>{skipped}</ul>
<footer>Screening only · HostCap-Screen v{e(__version__)} · Developed by Shaibu Ibrahim, P.E. · Cite: doi:{e(__doi__)} · GPL-3.0-or-later</footer>
</body></html>"""
    Path(path).write_text(doc, encoding="utf-8")
