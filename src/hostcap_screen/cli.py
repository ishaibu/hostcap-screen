"""Command-line interface: hostcap-screen run ..."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import __version__
from .criteria import load_criteria
from .engine import Screener
from .network import load_network
from .dashboard import write_dashboard
from .report import write_clusters_csv, write_csv, write_factors_csv, write_html, write_json


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="hostcap-screen", description="Transmission injection capability screening")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run", help="Screen one or more buses")
    r.add_argument("--case", default="ieee39", help="'ieee39', a PSS/E .raw file (v32, v33, v35), or a pandapower .json file")
    r.add_argument("--criteria", default=None, help="YAML criteria file (defaults used if omitted)")
    r.add_argument("--buses", default=None, help="Comma-separated bus labels, e.g. 4,16,26 (default: all)")
    r.add_argument("--pmax", type=float, default=2000.0, help="Search maximum in MW (default 2000)")
    r.add_argument("--tol", type=float, default=1.0, help="Search tolerance in MW (default 1)")
    r.add_argument("--redispatch", choices=["proportional", "slack"], default="proportional")
    r.add_argument("--reactive", choices=["voltage", "unity"], default="voltage",
                   help="voltage: plant regulates its bus within the power factor limit; unity: Q = 0")
    r.add_argument("--pf", type=float, default=0.95, help="Power factor limit for voltage mode (default 0.95)")
    r.add_argument("--workers", type=int, default=1, help="Parallel processes (default 1)")
    r.add_argument("--no-gen-outages", action="store_true", help="Do not study generator outages")
    r.add_argument("--no-next-limit", action="store_true", help="Skip the upgrade (next limit) search (faster)")
    r.add_argument("--no-q-limits", action="store_true",
                   help="Do not enforce existing generators' reactive power limits (v0.1.0 behavior)")
    r.add_argument("--contingency-rating", choices=["A", "B", "C"], default=None,
                   help="PSS/E rating used after an outage (default B, or the criteria file's value)")
    r.add_argument("--min-kv", type=float, default=None,
                   help="Screen only buses at or above this nominal voltage in kV (default: all buses)")
    r.add_argument("--linear-only", action="store_true",
                   help="Fast first pass: linear (DC) thermal estimates only, no AC search")
    r.add_argument("--cluster", action="append", default=[], metavar="BUS:MW,BUS:MW",
                   help="Screen plants together, e.g. 17:400,18:400 (repeat for more clusters; "
                        "optionally named: North=17:400,18:400)")
    r.add_argument("--clusters", default=None, help="YAML file with named clusters (see 'hostcap-screen example')")
    r.add_argument("--out", default="hostcap_results", help="Output folder")
    r.add_argument("--debug", action="store_true", help="Show the full Python error trace")
    e = sub.add_parser("example", help="Write example criteria and cluster files to start from")
    e.add_argument("--out", default="hostcap_example", help="Folder for the example files")
    e.add_argument("--debug", action="store_true", help=argparse.SUPPRESS)
    return p


EXAMPLE_CLUSTERS = """# HostCap-Screen clusters: plants screened together.
# Each plant: bus label and requested size in MW. The tool reports whether
# the requested sizes fit together and the largest total that fits when all
# plants grow together at the same size ratio.
#   hostcap-screen run --clusters clusters_example.yaml
clusters:
  - name: Buses 17 and 18
    plants:
      "17": 400
      "18": 400
  - name: Buses 16 and 17
    plants:
      "16": 30
      "17": 300
"""


def parse_cluster_arg(text: str, n: int):
    """'17:400,18:400' or 'Name=17:400,18:400' -> (name, {label: MW})."""
    name, _, body = text.rpartition("=")
    name = name.strip() or f"C{n}"
    plants = {}
    for part in body.split(","):
        if not part.strip():
            continue
        if ":" not in part:
            raise ValueError(f"Cluster '{text}': write each plant as BUS:MW, for example 17:400")
        b, mw = part.split(":", 1)
        try:
            plants[b.strip()] = float(mw)
        except ValueError:
            raise ValueError(f"Cluster '{text}': '{mw.strip()}' is not a number of MW") from None
    return name, plants


def load_clusters(path):
    import yaml
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Clusters file not found: {path}")
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
    except yaml.YAMLError as err:
        raise ValueError(f"Clusters file {p.name} is not valid YAML: {err}") from None
    items = data.get("clusters") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError(f"Clusters file {p.name} must contain a 'clusters:' list (see 'hostcap-screen example')")
    out = []
    for n, c in enumerate(items, 1):
        if not isinstance(c, dict) or not isinstance(c.get("plants"), dict):
            raise ValueError(f"Clusters file {p.name}: cluster {n} needs 'plants:' with bus: MW lines")
        try:
            out.append((str(c.get("name") or f"C{n}"), {str(k): float(v) for k, v in c["plants"].items()}))
        except (TypeError, ValueError):
            raise ValueError(f"Clusters file {p.name}: cluster {n} has a size that is not a number") from None
    return out


def _check_clusters(net, clusters) -> None:
    from .network import label_to_index
    for name, plants in clusters:
        if len(plants) < 2:
            raise ValueError(f"Cluster {name}: a cluster needs at least two plants")
        for bus, mw in plants.items():
            label_to_index(net, bus)
            if not mw > 0:
                raise ValueError(f"Cluster {name}: every plant needs a size above 0 MW (bus {bus})")


def _example(args) -> int:
    from importlib.resources import files
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "criteria_example.yaml").write_text(files("hostcap_screen.data").joinpath("criteria_example.yaml")
                                              .read_text(encoding="utf-8"), encoding="utf-8")
    (out / "clusters_example.yaml").write_text(EXAMPLE_CLUSTERS, encoding="utf-8")
    print(f"Wrote criteria_example.yaml and clusters_example.yaml to {out.resolve()}")
    print("Try:")
    print(f"  hostcap-screen run --buses 4,16,17 --criteria {out / 'criteria_example.yaml'}")
    print(f"  hostcap-screen run --buses 17,18 --clusters {out / 'clusters_example.yaml'}")
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return _run(args)
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 130
    except (ValueError, FileNotFoundError, NotImplementedError, RuntimeError, KeyError) as err:
        if getattr(args, "debug", False):
            raise
        msg = err.args[0] if err.args else str(err)
        print(f"Error: {msg}", file=sys.stderr)
        return 2


def _run(args) -> int:
    if args.command == "example":
        return _example(args)
    t0 = time.time()
    clusters = [parse_cluster_arg(c, n) for n, c in enumerate(args.cluster, 1)]
    if args.clusters:
        clusters += load_clusters(args.clusters)
    if args.linear_only and clusters:
        raise ValueError("--linear-only gives estimates only; run clusters with the full AC screen")
    net = load_network(args.case)
    _check_clusters(net, clusters)       # before any screening, so input errors show at once
    crit = load_criteria(args.criteria)
    if args.contingency_rating:
        crit.contingency_rating = args.contingency_rating
    s = Screener(net, crit, redispatch=args.redispatch, reactive=args.reactive,
                 pf_limit=args.pf, pmax_mw=args.pmax, tol_mw=args.tol,
                 include_gen_outages=not args.no_gen_outages, next_limit=not args.no_next_limit,
                 enforce_q_limits=not args.no_q_limits)
    labels = [b.strip() for b in args.buses.split(",") if b.strip()] if args.buses else None
    if args.min_kv is not None:
        from .network import candidate_labels, label_to_index
        pool = labels if labels is not None else candidate_labels(net)
        labels = [b for b in pool if float(net.bus.at[label_to_index(net, b), "vn_kv"]) >= args.min_kv]
        if not labels:
            raise ValueError(f"No bus at or above {args.min_kv:g} kV to screen")
        print(f"  screening {len(labels)} bus(es) at or above {args.min_kv:g} kV")
    if clusters and labels is not None:      # each cluster plant is also screened alone, for comparison
        labels += [b for _, pl in clusters for b in pl if b not in labels]
    print(f"HostCap-Screen {__version__}: {len(s.contingencies)} outages studied, {len(s.skipped)} skipped")
    for note in net.get("hostcap_notes", []) or []:
        print(f"  note: {note}")

    def progress(n, total, r):
        print(f"  [{n}/{total}] bus {r.bus}: {r.capability_mw:.0f} MW  ({r.status})", flush=True)

    if args.linear_only:
        if clusters:
            raise ValueError("--linear-only gives estimates only; run clusters with the full AC screen")
        results = s.screen_linear(labels)
        for n, r in enumerate(results, 1):
            progress(n, len(results), r)
    else:
        results = s.screen(labels, progress=progress, workers=args.workers)
    solo = {r.bus: r.capability_mw for r in results}
    cres = []
    for name, plants in clusters:
        c = s.screen_cluster(name, plants)
        c.solo = {b: solo[str(b)] for b in c.plants if str(b) in solo}
        cres.append(c)
        verdict = "fits as requested" if c.fits else "does not fit as requested"
        print(f"  cluster {name}: {c.requested_mw:g} MW requested, {verdict}; largest total {c.capability_mw:.0f} MW", flush=True)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    write_csv(results, out / "hostcap_results.csv", s)
    write_factors_csv(results, s, out / "hostcap_factors.csv")
    write_clusters_csv(cres, out / "hostcap_clusters.csv")
    write_json(results, s, out / "hostcap_results.json", cres)
    write_html(results, s, out / "hostcap_report.html", cres)
    write_dashboard(out / "hostcap_dashboard.html", s, results, clusters=cres)
    print(f"Done in {time.time() - t0:.0f} s. Outputs in {out.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
