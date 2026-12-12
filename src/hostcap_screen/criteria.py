"""Planning criteria for HostCap-Screen.

Criteria are user-editable through a YAML file. The defaults are common
steady-state screening values. They are NOT the official planning criteria
of any ISO, RTO, or utility. NERC TPL-001 leaves the specific limits to each
Transmission Planner and Planning Coordinator, so users should replace these
values with the criteria that apply to their system.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

import yaml

PROFILE_NAME_DEFAULT = "Generic planning screen (not an ISO/utility criterion)"


@dataclass
class VoltageBand:
    """Voltage limits (per unit) for buses within a nominal-kV range."""

    kv_min: float = 0.0          # inclusive
    kv_max: float = 1.0e9        # inclusive
    v_min_normal: float = 0.95
    v_max_normal: float = 1.05
    v_min_contingency: float = 0.90
    v_max_contingency: float = 1.10


@dataclass
class Criteria:
    profile_name: str = PROFILE_NAME_DEFAULT

    # Default voltage limits (used when no kV band or bus override applies)
    v_min_normal: float = 0.95
    v_max_normal: float = 1.05
    v_min_contingency: float = 0.90
    v_max_contingency: float = 1.10

    # Thermal limits, percent of the rating used for each condition
    thermal_normal_pct: float = 100.0
    thermal_contingency_pct: float = 100.0
    # Emergency rating as a percent of the normal rating. Used only when the
    # network data carries a single rating (as the IEEE 39-bus case does).
    emergency_rating_pct_of_normal: float = 100.0
    # PSS/E rating used after an outage: "A" (RATEA, normal), "B" (RATEB,
    # usually the emergency rating) or "C" (RATEC). Where that rating is 0,
    # RATEA times emergency_rating_pct_of_normal is used. The base case always
    # uses RATEA. Network models without separate ratings are not affected.
    contingency_rating: str = "B"

    # Only buses at or above this nominal voltage are monitored for voltage
    monitor_min_kv: float = 0.0

    # A violation that already exists with 0 MW injected is reported only if
    # the new plant worsens it by more than these tolerances.
    preexisting_tol_pu: float = 0.005
    preexisting_tol_pct: float = 1.0
    # "worsen": pre-existing violations count only if worsened beyond tolerance
    # "ignore": pre-existing violations never limit the plant (they are still reported)
    preexisting_policy: str = "worsen"

    voltage_bands: list[VoltageBand] = field(default_factory=list)
    # Per-bus overrides, keyed by bus label: {label: {v_min_normal: ..., ...}}
    bus_overrides: dict = field(default_factory=dict)

    # ---------------------------------------------------------------
    def voltage_limits(self, bus_label, vn_kv: float, contingency: bool) -> tuple[float, float]:
        """Return (v_min, v_max) in per unit for a bus and system condition."""
        vmin = self.v_min_contingency if contingency else self.v_min_normal
        vmax = self.v_max_contingency if contingency else self.v_max_normal
        for band in self.voltage_bands:
            if band.kv_min <= vn_kv <= band.kv_max:
                vmin = band.v_min_contingency if contingency else band.v_min_normal
                vmax = band.v_max_contingency if contingency else band.v_max_normal
                break
        ov = self.bus_overrides.get(str(bus_label))
        if ov:
            key_min = "v_min_contingency" if contingency else "v_min_normal"
            key_max = "v_max_contingency" if contingency else "v_max_normal"
            vmin = float(ov.get(key_min, vmin))
            vmax = float(ov.get(key_max, vmax))
        return vmin, vmax

    def thermal_limit_pct(self, contingency: bool) -> float:
        """Loading limit in percent of the NORMAL rating carried by the model."""
        if contingency:
            return self.thermal_contingency_pct * self.emergency_rating_pct_of_normal / 100.0
        return self.thermal_normal_pct

    def validate(self) -> None:
        pairs = [(self.v_min_normal, self.v_max_normal), (self.v_min_contingency, self.v_max_contingency)]
        pairs += [(b.v_min_normal, b.v_max_normal) for b in self.voltage_bands]
        pairs += [(b.v_min_contingency, b.v_max_contingency) for b in self.voltage_bands]
        for lo, hi in pairs:
            if not (0.5 < lo < hi < 1.5):
                raise ValueError(f"Invalid voltage limits: min={lo}, max={hi} (per unit)")
        for name in ("thermal_normal_pct", "thermal_contingency_pct", "emergency_rating_pct_of_normal"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if str(self.contingency_rating).upper() not in ("A", "B", "C"):
            raise ValueError("contingency_rating must be 'A', 'B' or 'C'")
        self.contingency_rating = str(self.contingency_rating).upper()
        if self.preexisting_policy not in ("worsen", "ignore"):
            raise ValueError("preexisting_policy must be 'worsen' or 'ignore'")
        if self.preexisting_tol_pu < 0 or self.preexisting_tol_pct < 0:
            raise ValueError("Pre-existing violation tolerances must be zero or positive")

    def to_dict(self) -> dict:
        return asdict(self)


def load_criteria(path: Optional[str | Path] = None) -> Criteria:
    """Load criteria from YAML. Missing keys keep their default values."""
    if path is None:
        crit = Criteria()
        crit.validate()
        return crit
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Criteria file not found: {path}")
    try:
        # utf-8-sig also reads files saved with a byte-order mark (PowerShell Out-File)
        data = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
    except yaml.YAMLError as err:
        raise ValueError(f"Criteria file {p.name} is not valid YAML: {err}") from None
    if not isinstance(data, dict):
        raise ValueError(f"Criteria file {p.name} must contain 'key: value' lines")
    known = set(Criteria.__dataclass_fields__)
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"Unknown criteria keys in {p.name}: {sorted(unknown)}")
    try:
        bands = [VoltageBand(**b) for b in data.pop("voltage_bands", []) or []]
        overrides = {str(k): v for k, v in (data.pop("bus_overrides", {}) or {}).items()}
        crit = Criteria(**data, voltage_bands=bands, bus_overrides=overrides)
        crit.validate()
    except TypeError as err:
        raise ValueError(f"Criteria file {p.name}: a value or key has the wrong form ({err})") from None
    return crit
