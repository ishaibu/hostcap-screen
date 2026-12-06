# Changelog

## Unreleased

- Dashboard footer links to the Zenodo DOI (10.5281/zenodo.24880850)
- Automated tests on Linux and Windows, Python 3.10 to 3.13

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
