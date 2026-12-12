# HostCap-Screen

[![tests](https://github.com/ishaibu/hostcap-screen/actions/workflows/tests.yml/badge.svg)](https://github.com/ishaibu/hostcap-screen/actions/workflows/tests.yml)
[![PyPI](https://img.shields.io/pypi/v/hostcap-screen?cacheSeconds=3600)](https://pypi.org/project/hostcap-screen/)
[![Python](https://img.shields.io/badge/python-3.10%E2%80%933.13-blue)](https://pypi.org/project/hostcap-screen/)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-green)](https://github.com/ishaibu/hostcap-screen/blob/main/LICENSE)
[![Interactive demo](https://img.shields.io/badge/demo-open%20in%20browser-0a9396)](https://ishaibu.github.io/hostcap-screen/demo/)
[![Open in Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/ishaibu/hostcap-screen/blob/main/examples/hostcap_screen_colab.ipynb)
[![Software DOI](https://img.shields.io/badge/software%20DOI-10.5281%2Fzenodo.24880850-blue)](https://doi.org/10.5281/zenodo.24880850)

**Screening of transmission injection capability for new generation.**

HostCap-Screen estimates how many megawatts (MW) of new generation — solar,
wind, or battery energy storage discharging — can connect at each bus of a
transmission network before a thermal or voltage limit is violated, in the
base case or after any single line or transformer outage (N-1).

> **Screening-level tool.** Results do not replace the interconnection
> studies performed by a transmission provider. They depend on the network
> model, dispatch, and criteria you supply.

<p align="center">
  <a href="https://ishaibu.github.io/hostcap-screen/demo/"><img src="https://raw.githubusercontent.com/ishaibu/hostcap-screen/main/docs/images/network-map.gif" width="760"
  alt="Network map of the IEEE 39-bus system: buses shaded by injection capability in MW, then a project-size slider from 50 to 600 MW turns buses green where the plant fits and red where it does not; selecting bus 17 highlights the overloaded line 17-18, marks the outage of line 15-16, and shows the upgrade value of 744 MW"></a>
</p>
<p align="center"><em>A full IEEE 39-bus screen (test data, generator reactive limits enforced): each bus is shaded by
the MW a new plant could inject before a thermal or voltage limit is reached, in the base case or after any single
outage. Drag the project size and see where a 200 MW plant fits (5 of 39 buses). Select bus 17: 583 MW, limited by
line 17-18 after the outage of line 15-16, rising to 744 MW if that line is upgraded.
<a href="https://ishaibu.github.io/hostcap-screen/demo/">Open the interactive demo</a> and try it yourself, on a computer or a phone.</em></p>

---

In distribution planning this quantity is usually called *hosting capacity*.
At transmission level this tool reports it as **transmission injection
capability**.

## What it does

For each candidate bus:

1. Adds a new plant at the bus.
2. Balances the added MW by reducing existing synchronous generators in
   proportion to their output (never below their minimum), or optionally by
   the slack source alone.
3. Runs an AC (alternating current) load flow for the base case and every
   single line, transformer and generator outage. A lost generator's output
   is picked up by the other units in proportion to their rating, up to
   their maximum (an approximation of equal-droop governor response); the
   slack source covers any remainder.
4. Uses a bisection search to find the largest output with no new
   violation, then spot-checks lower outputs to confirm the result.
5. Reports the capability, the binding element, the outage that causes it,
   the direction of flow on the binding branch, and the plant's reactive
   power.
6. When a line or transformer is the limit, repeats the search with that
   element treated as upgraded, to report the **capability if upgraded**
   and the next limit.
7. Reports **sensitivities**: how many MW appear on each branch for every
   100 MW the plant injects (distribution factors), in the base case and
   after the worst outage for that branch.

It can also screen **clusters**: plants at several buses studied together,
as in an interconnection cluster study (see [Clusters](#clusters)).

## Install

Requires Python 3.10 or newer.

```bash
pip install hostcap-screen                 # core tool
pip install "hostcap-screen[psse]"         # adds PSS/E .raw import (pypowsybl)
pip install "hostcap-screen[fast,psse]"    # also numba for faster load flows
```

**Live demo (IEEE 39-bus):** https://ishaibu.github.io/hostcap-screen/demo/

**Try it without installing:** the
[Colab notebook](https://colab.research.google.com/github/ishaibu/hostcap-screen/blob/main/examples/hostcap_screen_colab.ipynb)
screens three buses, shows their distribution factors, screens a cluster
and opens the dashboard, in a few minutes in your browser.

From a local copy of this repository:

```bash
pip install -e .
```

## Quick start

Screen every bus of the built-in IEEE 39-bus system with default criteria:

```bash
hostcap-screen run --out results
```

Screen your own PSS/E case (versions 32, 33 and 35):

```bash
hostcap-screen run --case my_case.raw --workers 2 --out results
```

Screen selected buses with your own criteria, using two parallel processes:

```bash
hostcap-screen run --buses 4,16,26 --criteria my_criteria.yaml --workers 2 --out results
```

Start from the example files (criteria and clusters):

```bash
hostcap-screen example --out my_files
```

Screen two plants together as a cluster, 400 MW each at buses 17 and 18:

```bash
hostcap-screen run --buses 17,18 --cluster "North=17:400,18:400" --out results
```

Fast first pass on a large network: linear (DC) thermal estimates for every
bus at 230 kV and above, in seconds to minutes; then screen the promising
buses with the full AC search:

```bash
hostcap-screen run --case big_case.raw --min-kv 230 --linear-only --out first_pass
```

Outputs in the `results` folder:

| File | Contents |
|---|---|
| `hostcap_results.csv` | One row per bus: capability, binding element, outage, value, limit |
| `hostcap_results.json` | Same, plus all violations at the limit, criteria, and run settings |
| `hostcap_factors.csv` | Distribution factors: for each bus, the branches its plant loads most, MW per 100 MW, base case and worst outage |
| `hostcap_clusters.csv` | One row per cluster (when clusters are given): fits or not, largest total, shares, binding element |
| `hostcap_report.html` | Plain printable report with criteria, clusters, pre-existing violations, and outages not studied |
| `hostcap_dashboard.html` | Interactive dashboard (opens offline): network map, rankings, sensitivities, clusters, sortable table, bus details, method and criteria |

The network map has two modes. **Capability** shades each bus on one indigo
scale with fixed bins (< 25, 25–100, 100–250, 250–500, ≥ 500 MW), so a
color means the same MW in every run; the five lowest buses pulse.
**My project** has a project-size slider: buses turn green (fits), amber
(fits with under 10% margin) or red (does not fit) as you drag. Selecting a
bus highlights its binding branch, with moving dashes showing the direction
of power flow, and marks the outage that causes it. Motion is switched off
for users who set "reduce motion" and when printing.

On phones and tablets the map zooms with the **+ / − / Fit** buttons or a
two-finger pinch, and pans with one finger once zoomed; on a computer,
hold Ctrl (⌘ on a Mac) and scroll. **Find bus** jumps to any bus by its
label, and a summary line under the map gives the selected bus's
capability, binding limit and upgrade value without scrolling. The
**Auto / Light / Dark** switch follows the device setting by default and
remembers your choice.

The **Sensitivities** view draws each branch's share of the selected bus's
plant as line width, in the base case or after the worst outage, with the
full table beside it. The **Clusters** view shows each cluster's verdict,
the largest total that fits, each plant's capability alone and together,
the binding element on the map and the branches the plants share. On
phones, the views sit behind three tabs and a **More** menu, the settings
fold into one summary line with **Edit**, and tables become cards.

The dashboard is one self-contained HTML file, so it can be emailed or
attached to a study file. A live example built from the IEEE 39-bus case is
in `docs/demo/index.html`; it lets you switch between the strict and lenient
pre-existing policies. Rebuild it with `python tools/build_demo.py`.

## Options

| Option | Default | Meaning |
|---|---|---|
| `--case` | `ieee39` | `ieee39`, a PSS/E `.raw` file, or a pandapower `.json` network file |
| `--criteria` | built-in | YAML criteria file (see `examples/criteria_example.yaml`) |
| `--buses` | all | Comma-separated bus labels |
| `--pmax` | 2000 | Search maximum, MW |
| `--tol` | 1 | Search tolerance, MW |
| `--redispatch` | `proportional` | `proportional` or `slack` |
| `--reactive` | `voltage` | `voltage`: plant holds its pre-project bus voltage within the power factor limit; `unity`: no reactive power |
| `--pf` | 0.95 | Power factor limit for `voltage` mode |
| `--workers` | 1 | Number of parallel processes |
| `--no-gen-outages` | off | Skip generator outages |
| `--no-next-limit` | off | Skip the upgrade (next limit) search; about 40% faster |
| `--no-q-limits` | off | Do not enforce generator reactive (Q) limits; for comparison with studies that ignore them |
| `--contingency-rating` | `B` | PSS/E rating used after an outage: `A`, `B` (RATEB) or `C` (RATEC) |
| `--min-kv` | all | Screen only buses at or above this nominal voltage, kV |
| `--linear-only` | off | Fast first pass: linear (DC) thermal estimates only, no AC search |
| `--cluster` | none | Plants screened together, e.g. `17:400,18:400` or `North=17:400,18:400`; repeat for more |
| `--clusters` | none | YAML file of named clusters (`hostcap-screen example` writes one) |
| `--debug` | off | Show the full Python traceback instead of a one-line error message |

`hostcap-screen example --out FOLDER` writes `criteria_example.yaml` and
`clusters_example.yaml` to start from.

## Criteria

NERC Reliability Standard TPL-001 requires each Transmission Planner and
Planning Coordinator to set its own steady-state limits, so there is no
single national set of values. The built-in profile uses common screening
values:

| Limit | Base case | After an outage |
|---|---|---|
| Voltage | 0.95–1.05 per unit | 0.90–1.10 per unit |
| Thermal | 100% of normal rating (RATEA) | 100% of emergency rating (RATEB for PSS/E cases) |

These are **not** the criteria of any ISO, RTO, or utility. Copy
`examples/criteria_example.yaml`, enter the criteria for your system, and
pass it with `--criteria`. You can set limits by voltage level and for
individual buses. The criteria used are printed in every report.

### Pre-existing violations

Many cases already have violations before any plant is added. The published
IEEE 39-bus case, for example, has N-1 line overloads at its base dispatch.
Two policies are available:

* `worsen` (default): a pre-existing violation limits the plant only if the
  plant worsens it by more than the tolerance (0.005 per unit or 1% loading).
* `ignore`: pre-existing violations never limit the plant.

Both policies list every pre-existing violation in the report.

## Clusters

Screening one bus at a time assumes the plant is the only new plant on the
grid. Interconnection queues study **clusters** of projects together,
because nearby projects load the same lines. Two plants that each fit
alone may not fit at the same time.

For each cluster, HostCap-Screen:

1. **Pass or fail:** adds every plant at its requested size at once and
   checks the base case and every outage, with the same criteria as a
   single plant. If it fails, it names the first limit reached.
2. **Largest total:** grows all plants together at the requested size
   ratio until the first limit, and reports each plant's share and the
   binding element.
3. **Context:** lists each plant's capability alone and the branches all
   the plants load in the same direction (from the distribution factors).

Example on the IEEE 39-bus system: buses 17 and 18 take 583 and 609 MW
alone, but together only about 669 MW (334 MW each), limited by line 3-18
after the outage of line 15-16. A request of 400 + 400 MW does not fit.

## Sensitivities and the linear estimate

Distribution factors come from the DC power-flow model of the network:
for each candidate bus, the MW on each branch per MW injected, balanced by
the same redispatch as the screen. After a branch outage they are updated
with line outage distribution factors (extended to several branches at
once for three-winding transformers). Generator outages use the base-case
factors. On the IEEE 39-bus system the factors agree with AC load flows to
within 0.031 MW per MW (tested at 5 buses and 4 outages).

The **linear estimate** of a bus is the smallest injection that takes any
monitored branch to its limit, in the base case or after any outage,
starting from the AC flows with no plant added. It covers thermal limits
only. The AC search starts near it, which saves load flows without
changing the result, and `--linear-only` reports it on its own as a fast
first pass for large networks. Where a thermal limit binds on the IEEE
39-bus system, the estimate is within a median of 3 MW of the AC result.

## Reactive power

In `voltage` mode the plant regulates its bus to the voltage that bus had
before the project, within a reactive range of ±tan(arccos(pf)) × P
(±0.329 × P at 0.95 power factor). If the limit is reached, reactive power
is held at the limit and the bus voltage floats. The ±0.95 range reflects
FERC Order No. 827, which applies at the high side of the generator
substation unless the transmission provider sets a different range.

Reactive limits of existing generators (QMIN and QMAX) are enforced in
every load flow: a generator that reaches a limit holds it and stops
regulating voltage. Use `--no-q-limits` only to compare with a study that
ignores them; results without limits are optimistic where reactive
support is short.

## PSS/E cases

`.raw` files are read with PowSyBl (`pypowsybl`) and converted to pandapower.
Every import is checked: the converted network's power flow is compared with
PowSyBl's own solution of the case, and the largest voltage and angle
differences are printed and shown in the report. The slack generator is
never redispatched or tripped; a lost generator's output is shared by the
other units in proportion to their machine MVA rating (MBASE). The star
buses of three-winding transformers are internal model points and are
neither screened nor monitored. A three-winding transformer trips as one
element (all three windings together), as it does in practice.

**Ratings:** the base case uses RATEA (normal). After an outage, RATEB
(emergency) is used by default; choose RATEA or RATEC with
`--contingency-rating` or the criteria key `contingency_rating`. RATEB and
RATEC are read directly from the branch and transformer records (versions
32 to 35; RATE1 to RATE3 in versions 34 and 35), because PowSyBl keeps only
RATEA. Where the chosen rating is 0, RATEA times
`emergency_rating_pct_of_normal` is used. Every violation records the
rating it was measured against.

## Modeling assumptions and limitations (v0.2)

* **Point of interconnection model:** the reactive range is applied at the
  point of interconnection bus. The plant's step-up transformer and collector
  system are not modeled.
* **Single rating models:** when the network carries one rating per branch,
  the emergency rating equals `emergency_rating_pct_of_normal` × normal
  (100% by default). The report notes this assumption.
* **Branch outages that island buses with load are not studied.** Outages
  that island only a generator are covered by that generator's outage.
  Generator outages that do not converge even with no plant added are
  listed for detailed study. Every skipped outage is listed in the report.
* **Generator pickup** is a steady-state approximation; it is not a
  frequency response study.
* **One plant at a time, or the clusters you define.** Clusters grow at a
  fixed size ratio; other ways of sharing capacity are not searched.
* **Linear factors and estimates** are DC approximations: thermal only,
  no voltages, and generator outages use base-case factors. The AC search
  always decides the reported capability.
* Double outages (N-1-1), stability,
  short-circuit strength, and ISO-specific deliverability methods are out of
  scope.
* **Accuracy of the search:** the reported value is feasible, and the true
  limit lies less than two tolerance steps above it.
* **PSS/E import:** RATEA is the normal rating and RATEB the emergency
  rating by default (see [PSS/E cases](#psse-cases)). Branches with
  RATEA = 0 are not monitored. HVDC lines, converter
  stations, static var compensators and batteries are not converted; the
  import notes list anything skipped.

## Validation

* Two-bus hand calculation (thermal limit, N-1 of parallel lines):
  engine 298.5 MW vs. hand calculation 298.8 MW (−0.09%).
* IEEE 39-bus: the binding result was rebuilt independently, outside the
  engine, and confirmed feasible at the reported value and violated two
  tolerance steps above it.
* Generator pickup: hand calculation (units capped at maximum, the rest
  shared by rating) matches exactly.
* Upgrade value at IEEE 39-bus bus 17 (583 → 744 MW): rebuilt by hand with
  a voltage-regulating plant and confirmed feasible at the reported value
  and violated two tolerance steps above it.
* Run time, IEEE 39-bus, all buses, default settings: about 6 minutes on
  2 processor cores (`--workers 2`). `--linear-only`: 4 seconds on the
  IEEE 39-bus system and about 8 minutes on one core for pandapower's
  1,354-bus PEGASE case (1,686 outages), where a full AC screen would take
  hours.
* Large cases: the dashboard and report list the 500 most severe
  pre-existing violations (the 1,354-bus case has over 100,000); the JSON
  output keeps all of them.
* PSS/E import: RATEA ratings, generator limits and slack handling checked
  against the `.raw` files; the WSCC 9-bus three-winding transformer limit
  rebuilt by hand. Import power-flow match: within 2e-8 pu (IEEE 14-bus)
  and 7e-6 pu (WSCC 9-bus).
* Emergency ratings: on the IEEE 39-bus PSS/E case (RATEA 175 MVA, RATEB
  192 MVA on line 1-2, and so on), post-outage loadings in percent of RATEB
  match an independent load flow's current-equivalent MVA divided by the
  raw RATEB value to 0.01 percentage points (8 branch/outage pairs).
* Distribution factors: within 0.031 MW per MW of AC load flows at 5 buses
  and 4 outages. Linear start of the search: all 39 buses give the same
  capability and upgrade value as without it (within the 1 MW tolerance).
* Cluster: buses 17 and 18 together, rebuilt by hand with two
  voltage-regulating plants: line 3-18 at 99.99% at 669 MW and 100.07% at
  670 MW after the outage of line 15-16, matching the tool.
* Unit tests: `pip install -e ".[test,psse]"` then `pytest -q`. The
  independent rechecks run their own load flows with generator reactive
  limits enforced, the same as the tool.

## How to cite

Please cite the archived release on Zenodo:

> Ibrahim, S. *HostCap-Screen: transmission injection capability screening*
> (software). Zenodo. https://doi.org/10.5281/zenodo.24880850

The DOI above always resolves to the latest version. Each version also has
its own DOI: 0.1.0 https://doi.org/10.5281/zenodo.24880851 and 0.1.1
https://doi.org/10.5281/zenodo.24994274. GitHub's **Cite this
repository** button gives the same reference in APA and BibTeX
(from `CITATION.cff`).

## Questions and feedback

Questions, results from your own cases, and feature requests are welcome in
[GitHub Discussions](https://github.com/ishaibu/hostcap-screen/discussions).
Please report bugs as [issues](https://github.com/ishaibu/hostcap-screen/issues).

## License

GPL-3.0-or-later. See `LICENSE`.

## Author

Shaibu Ibrahim, P.E.
