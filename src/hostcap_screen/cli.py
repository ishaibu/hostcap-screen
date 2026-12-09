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
from .report import write_csv, write_html, write_json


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
    r.add_argument("--out", default="hostcap_results", help="Output folder")
    r.add_argument("--debug", action="store_true", help="Show the full Python error trace")
    return p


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
    t0 = time.time()
    net = load_network(args.case)
    crit = load_criteria(args.criteria)
    s = Screener(net, crit, redispatch=args.redispatch, reactive=args.reactive,
                 pf_limit=args.pf, pmax_mw=args.pmax, tol_mw=args.tol,
                 include_gen_outages=not args.no_gen_outages, next_limit=not args.no_next_limit,
                 enforce_q_limits=not args.no_q_limits)
    labels = [b.strip() for b in args.buses.split(",")] if args.buses else None
    print(f"HostCap-Screen {__version__}: {len(s.contingencies)} outages studied, {len(s.skipped)} skipped")
    for note in net.get("hostcap_notes", []) or []:
        print(f"  note: {note}")

    def progress(n, total, r):
        print(f"  [{n}/{total}] bus {r.bus}: {r.capability_mw:.0f} MW  ({r.status})", flush=True)

    results = s.screen(labels, progress=progress, workers=args.workers)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    write_csv(results, out / "hostcap_results.csv")
    write_json(results, s, out / "hostcap_results.json")
    write_html(results, s, out / "hostcap_report.html")
    write_dashboard(out / "hostcap_dashboard.html", s, results)
    print(f"Done in {time.time() - t0:.0f} s. Outputs in {out.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
