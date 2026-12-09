# Changelog

## 0.1.1 (2026-12-09)

### Results change in this version

- Generator reactive (Q) limits are now enforced in every screening load
  flow, as they already were in the PSS/E import check. Results are lower
  (more realistic) where reactive support is short. IEEE 39-bus bus 4:
  276 MW in 0.1.0, 234 MW in 0.1.1. Use `--no-q-limits` to reproduce the
  0.1.0 behavior.
- A three-winding transformer now trips as one element (all three
  windings together). Version 0.1.0 tripped each winding separately. The
  WSCC 9-bus test case gives the same capabilities either way.

### Fixed

- A load flow that did not converge was labeled as a limit type of its own
  ("Did not converge") instead of being mixed with voltage limits.
- CSV download from the dashboard no longer prefixes negative numbers
  with an apostrophe.
- PowSyBl and Java start-up messages and pypowsybl deprecation warnings no
  longer appear during PSS/E import.
- Criteria files saved with a byte-order mark (BOM), for example by Windows
  Notepad, now load.
- Errors (unknown bus, missing or malformed criteria file) print one
  clear line instead of a Python traceback; `--debug` shows the traceback.

### Added

- Dashboard map zoom and pan: + / − / Fit buttons, pinch and one-finger
  pan on touch screens, Ctrl + scroll on a computer.
- Find bus box, and a summary line for the selected bus on phones.
- Auto / Light / Dark theme switch that remembers the choice.
- Plain HTML report: wide tables scroll inside their box on phones.
- `--no-q-limits` and `--debug` options.
- Dashboard and report footers cite the Zenodo DOI (10.5281/zenodo.24880850);
  links use an accessible teal in light and dark mode.
- README: animated network map from the demo, and badges for Python,
  license and the demo.
- Automated tests on Linux and Windows, Python 3.10 to 3.13, and
  publishing to PyPI from a GitHub release (Trusted Publishing).

## 0.1.0 (2026-12-06)

- Transmission injection capability screening with AC load flow
- Base case and N-1 line, transformer and generator outages; generator pickup in proportion to rating; islanding outages listed and skipped (generator-only islands covered by the generator outage)
- Capability if upgraded: repeat search with the binding branch treated as upgraded, with the next limit reported
- Flow direction on the binding branch
- Proportional redispatch of synchronous generators (or slack only)
- Reactive power modes: voltage control within a power factor limit (default 0.95), or unity
- YAML criteria with voltage bands by kV, per-bus overrides, and pre-existing violation policy
- CSV, JSON, and HTML outputs
- Interactive offline dashboard: network map with binding element and outage highlighted, rankings, sortable table, bus details, pre-existing issues, outages, method and criteria; light and dark mode; phone layout; Print / PDF and CSV download
- Map modes: Capability (fixed MW bins, one indigo scale) and My project (project-size slider, fits / tight / does not fit)
- Animations matching the suite: one-time entrance, pulsing rings, moving dashes on the binding branch, outage marker; reduced-motion and print support
- Public demo (IEEE 39-bus) with a switch between strict and lenient pre-existing policies
- PSS/E .raw import (versions 32, 33, 35) through PowSyBl, with RATEA ratings, generator limits, three-winding transformers and a power-flow match check
- Command-line interface with optional parallel processes
