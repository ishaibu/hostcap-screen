"""Build the public demo dashboard (docs/demo/index.html).

Runs the IEEE 39-bus case twice, strict and lenient pre-existing policy, and
writes one dashboard with a switch between the two result sets. Each set also
screens two example clusters (plants studied together).

    python tools/build_demo.py [--workers 2]
"""

import argparse
import pickle
from pathlib import Path

from hostcap_screen.criteria import Criteria
from hostcap_screen.dashboard import write_dashboard
from hostcap_screen.engine import Screener
from hostcap_screen.network import load_network

ROOT = Path(__file__).resolve().parents[1]

CLUSTERS = [
    ("Buses 17 and 18", {"17": 400.0, "18": 400.0}),
    ("Buses 16 and 17", {"16": 30.0, "17": 300.0}),
]


def run_clusters(screener, results):
    solo = {r.bus: r.capability_mw for r in results}
    out = []
    for name, plants in CLUSTERS:
        c = screener.screen_cluster(name, plants)
        c.solo = {b: solo[b] for b in plants if b in solo}
        out.append(c)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--cache", default=None, help="Reuse results saved in this file (for layout work only)")
    args = ap.parse_args()

    cache = Path(args.cache) if args.cache else None
    if cache and cache.exists():
        strict, rs, cs, lenient, rl, cl = pickle.loads(cache.read_bytes())
    else:
        net = load_network("ieee39")
        strict = Screener(net, Criteria(preexisting_policy="worsen"))
        rs = strict.screen(workers=args.workers)
        cs = run_clusters(strict, rs)
        lenient = Screener(net, Criteria(preexisting_policy="ignore"))
        rl = lenient.screen(workers=args.workers)
        cl = run_clusters(lenient, rl)
        if cache:
            cache.write_bytes(pickle.dumps((strict, rs, cs, lenient, rl, cl)))

    out = ROOT / "docs" / "demo" / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    write_dashboard(out, strict, rs, compare=("Lenient (pre-existing violations ignored)", lenient, rl, cl), clusters=cs)
    print(f"Demo written: {out}")


if __name__ == "__main__":
    main()
