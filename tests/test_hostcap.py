"""Tests for HostCap-Screen. Run with:  pytest -q"""

import math

import numpy as np
import pandapower as pp
import pytest

from hostcap_screen.criteria import Criteria, load_criteria
from hostcap_screen.cli import main
from hostcap_screen.dashboard import write_dashboard
from hostcap_screen.engine import Screener
from hostcap_screen.network import add_bus_labels, load_network
from hostcap_screen.redispatch import proportional_pickup, proportional_reduction, redispatch_headroom


# ---------------------------------------------------------------- criteria
def test_default_criteria_valid():
    c = load_criteria()
    assert c.voltage_limits("1", 345, False) == (0.95, 1.05)
    assert c.voltage_limits("1", 345, True) == (0.90, 1.10)


def test_yaml_bands_and_overrides(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text(
        "voltage_bands:\n"
        "  - {kv_min: 200, kv_max: 500, v_min_normal: 0.97, v_max_normal: 1.04,"
        " v_min_contingency: 0.93, v_max_contingency: 1.06}\n"
        "bus_overrides:\n  7: {v_max_normal: 1.07}\n"
        "emergency_rating_pct_of_normal: 120\n"
    )
    c = load_criteria(f)
    assert c.voltage_limits("1", 345, False) == (0.97, 1.04)
    assert c.voltage_limits("1", 138, False) == (0.95, 1.05)      # outside band: defaults
    assert c.voltage_limits("7", 345, False) == (0.97, 1.07)      # bus override wins
    assert c.thermal_limit_pct(True) == pytest.approx(120.0)


def test_bad_criteria_rejected(tmp_path):
    f = tmp_path / "bad.yaml"
    f.write_text("v_min_normal: 1.10\n")
    with pytest.raises(ValueError):
        load_criteria(f)
    f.write_text("not_a_key: 1\n")
    with pytest.raises(ValueError):
        load_criteria(f)


# ---------------------------------------------------------------- redispatch
def test_redispatch_conserves_mw_and_respects_minimum():
    p0 = np.array([500.0, 300.0, 200.0])
    pmin = np.array([0.0, 250.0, 0.0])
    p = proportional_reduction(p0, pmin, 400.0)
    assert p0.sum() - p.sum() == pytest.approx(400.0)
    assert np.all(p >= pmin - 1e-9)
    assert p[1] == pytest.approx(250.0)                     # clipped at minimum
    assert redispatch_headroom(p0, pmin) == pytest.approx(750.0)
    with pytest.raises(ValueError):
        proportional_reduction(p0, pmin, 751.0)


def test_pickup_by_rating_with_caps():
    """Hand calculation: unit 1 caps at its maximum (+10 MW); the other
    140 MW is shared 200:300 by rating (+56, +84)."""
    p = proportional_pickup(np.array([90.0, 100.0, 100.0]), np.array([100.0, 200.0, 300.0]),
                            np.array([100.0, 200.0, 300.0]), 150.0)
    assert p == pytest.approx([100.0, 156.0, 184.0])
    # more than the headroom: units go to maximum, the rest is left to the slack
    p2 = proportional_pickup(np.array([90.0, 100.0]), np.array([100.0, 120.0]), np.array([1.0, 1.0]), 100.0)
    assert p2 == pytest.approx([100.0, 120.0])


# ------------------------------------------------- analytic two-bus check
def _two_bus(i_max_ka=0.5):
    net = pp.create_empty_network()
    b0 = pp.create_bus(net, 345, name="1")
    b1 = pp.create_bus(net, 345, name="2")
    pp.create_ext_grid(net, b0, vm_pu=1.0)
    # two parallel lines so that a single outage does not island bus 2
    for _ in range(2):
        pp.create_line_from_parameters(net, b0, b1, length_km=10, r_ohm_per_km=0.02,
                                       x_ohm_per_km=0.3, c_nf_per_km=0.0, max_i_ka=i_max_ka)
    add_bus_labels(net)
    return net


def test_two_bus_thermal_matches_hand_calculation():
    """N-1 of one of two parallel lines leaves one line carrying all output.

    Limit: I = I_max  ->  P = sqrt(3) * V_LL * I_max (unity power factor).
    Bus 2 voltage rises slightly, so compare within 1.5 %.
    """
    net = _two_bus(0.5)
    s = Screener(net, Criteria(), redispatch="slack", reactive="unity", pmax_mw=2000, tol_mw=0.5)
    r = s.screen_bus("2")
    p_hand = math.sqrt(3) * 345 * 0.5
    assert r.binding.kind == "thermal_line"
    assert "Outage" in r.binding.condition
    assert r.capability_mw == pytest.approx(p_hand, rel=0.015)


# ------------------------------------------------- IEEE 39-bus checks
@pytest.fixture(scope="module")
def ieee39():
    return load_network("ieee39")


def test_ieee39_outage_inventory(ieee39):
    s = Screener(ieee39, Criteria(), reactive="unity")
    n_all = len(ieee39.line) + len(ieee39.trafo) + len(ieee39.gen)
    assert len(s.contingencies) + len(s.skipped) == n_all
    assert sum(1 for k, _ in s.contingencies if k == "gen") >= 8
    covered = [w for _, w in s.skipped if "covered by the generator outage" in w]
    assert len(covered) == 8                                    # step-up transformers / radial gen ties
    s2 = Screener(ieee39, Criteria(), reactive="unity", include_gen_outages=False)
    assert not any(k == "gen" for k, _ in s2.contingencies)
    assert s.headroom == pytest.approx(ieee39.gen.p_mw.sum())   # all min_p_mw are 0 in case39


def test_ieee39_independent_recheck(ieee39):
    """Rebuild the binding case by hand, outside the engine, and confirm it."""
    s = Screener(ieee39, Criteria(preexisting_policy="ignore"), reactive="unity", tol_mw=1.0)
    r = s.screen_bus("16")
    assert r.binding is not None and r.binding.kind == "thermal_line"
    line_idx = int(r.binding.element.split("#")[1].rstrip(")"))
    out_idx = int(r.binding.condition.split("#")[1].rstrip(")"))

    def loading_at(p):
        n = load_network("ieee39")
        scale = 1.0 - p / n.gen.p_mw.sum()               # proportional, all minimums are 0
        n.gen.p_mw *= scale
        pp.create_sgen(n, int(n.bus.index[n.bus.label == "16"][0]), p_mw=p, q_mvar=0.0)
        n.line.at[out_idx, "in_service"] = False
        pp.runpp(n, numba=False, enforce_q_lims=True)
        return n.res_line.at[line_idx, "loading_percent"]

    # Guarantee: the reported value is feasible, and the true limit lies
    # within two tolerance steps above it (bisection gap + rounding down).
    assert loading_at(r.capability_mw) <= 100.0 + 1e-6
    assert loading_at(r.capability_mw + 2.0) > 100.0


def test_ieee39_policy_and_reactive_limits(ieee39):
    strict = Screener(ieee39, Criteria(preexisting_policy="worsen"), reactive="voltage").screen_bus("16")
    loose = Screener(ieee39, Criteria(preexisting_policy="ignore"), reactive="voltage").screen_bus("16")
    assert strict.capability_mw <= loose.capability_mw
    for r in (strict, loose):
        assert abs(r.plant_q_mvar) <= math.tan(math.acos(0.95)) * r.capability_mw + 1e-3


def test_cli_writes_outputs(tmp_path):
    from hostcap_screen.cli import main
    assert main(["run", "--buses", "4", "--out", str(tmp_path)]) == 0
    for name in ("hostcap_results.csv", "hostcap_results.json", "hostcap_report.html"):
        assert (tmp_path / name).stat().st_size > 0


def test_example_criteria_file_loads():
    from pathlib import Path
    c = load_criteria(Path(__file__).parent.parent / "examples" / "criteria_example.yaml")
    assert c.voltage_limits("1", 345, True) == (0.92, 1.08)
    assert c.voltage_limits("1", 138, True) == (0.90, 1.10)


# ---------------------------------------------------------------- dashboard
def _embedded(html):
    import json, re
    m = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(m.group(1).replace("<\\/", "</"))


def test_dashboard_matches_results_and_is_safe(tmp_path, ieee39):
    from hostcap_screen.dashboard import write_dashboard
    s = Screener(ieee39, Criteria(), reactive="unity")
    res = s.screen(["4", "16"])
    res[0].bus = "4</script><script>alert(1)</script>"      # hostile label must not break out
    out = tmp_path / "d.html"
    write_dashboard(out, s, res)
    html = out.read_text(encoding="utf-8")
    assert html.count("</script>") == 3                       # theme, data and app scripts only
    assert "[hidden]{display:none!important}" in html         # single-run pages hide the results switch
    d = _embedded(html)
    rows = d["sets"][0]["rows"]
    assert [r["mw"] for r in rows] == [round(r.capability_mw, 1) for r in res]
    assert rows[1]["b"]["eid"] == res[1].binding.element_id
    assert rows[1]["nx"] == (None if res[1].next_mw is None else round(res[1].next_mw, 1))
    assert rows[1]["b"]["ff"] == res[1].binding.flow_from
    assert set(d["map"]["gens"].values()) <= {n["bus"] for n in d["map"]["nodes"]}
    assert "Shaibu Ibrahim" in d["author"] and d["license"] == "GPL-3.0-or-later"
    assert len(d["map"]["nodes"]) == 39 and "one-line drawing" in d["map"]["note"]


def test_cli_writes_dashboard(tmp_path):
    from hostcap_screen.cli import main
    assert main(["run", "--buses", "4", "--out", str(tmp_path)]) == 0
    assert (tmp_path / "hostcap_dashboard.html").stat().st_size > 10_000



# ------------------------------------------------- generator outage and next limit
def test_generator_outage_dispatch_and_restore(ieee39):
    s = Screener(ieee39, Criteria(), reactive="unity")
    before = s.base.gen.p_mw.copy()
    state = ("gen", 0)                                          # unit at bus 30, 250 MW
    s._apply_outage(s.base, state, out=True)
    assert not s.base.gen.at[0, "in_service"]
    on = s.base.gen.index[s.base.gen.in_service]
    assert (s.base.gen.loc[on, "p_mw"] <= s.base.gen.loc[on, "max_p_mw"] + 1e-9).all()
    assert s.base.gen.loc[on, "p_mw"].sum() - before[on].sum() == pytest.approx(250.0)
    s._apply_outage(s.base, state, out=False)
    assert (s.base.gen.p_mw == before).all() and s.base.gen.at[0, "in_service"]


def test_next_limit_independent_recheck(ieee39):
    """Upgrade value at bus 17 (voltage-control plant), rebuilt by hand
    outside the engine with a voltage-regulating generator at the bus."""
    s = Screener(ieee39, Criteria(preexisting_policy="ignore"), reactive="voltage")
    r = s.screen_bus("17")
    assert r.binding.kind == "thermal_line" and r.next_mw is not None and r.next_mw > r.capability_mw
    first = int(r.binding.element_id.split(":")[1])
    nb = r.next_binding
    assert nb is not None and nb.element_id != r.binding.element_id
    ref = load_network("ieee39")
    pp.runpp(ref, numba=False, enforce_q_lims=True)
    b17 = int(ref.bus.index[ref.bus.label == "17"][0])
    v17 = float(ref.res_bus.vm_pu.at[b17])                      # pre-project voltage held by the plant

    def solve(p, outage_id):
        n = load_network("ieee39")
        n.gen.p_mw *= 1.0 - p / n.gen.p_mw.sum()
        g = pp.create_gen(n, b17, p_mw=p, vm_pu=v17)
        if outage_id:
            kind, i = outage_id.split(":")
            assert kind in ("line", "trafo")
            getattr(n, kind).at[int(i), "in_service"] = False
        pp.runpp(n, numba=False, enforce_q_lims=True)
        assert abs(n.res_gen.at[g, "q_mvar"]) <= math.tan(math.acos(0.95)) * p + 1e-6   # within +/-0.95 pf
        return n

    kind, idx = nb.element_id.split(":")
    res = "res_line" if kind == "line" else "res_trafo"
    assert getattr(solve(r.next_mw, nb.outage_id), res).at[int(idx), "loading_percent"] <= 100.0 + 1e-6
    assert getattr(solve(r.next_mw + 2.0, nb.outage_id), res).at[int(idx), "loading_percent"] > 100.0
    # the first binding line really is over its limit at the next-limit output
    assert solve(r.next_mw, r.binding.outage_id).res_line.at[first, "loading_percent"] > 100.0


def test_unity_pf_is_voltage_limited_at_bus17(ieee39):
    """Without reactive support, bus 17 hits a voltage limit before the line limit."""
    r = Screener(ieee39, Criteria(preexisting_policy="ignore"), reactive="unity", next_limit=False).screen_bus("17")
    rv = Screener(ieee39, Criteria(preexisting_policy="ignore"), reactive="voltage", next_limit=False).screen_bus("17")
    assert r.binding.kind == "voltage_high" and r.capability_mw < rv.capability_mw


def test_flow_direction_matches_physics(ieee39):
    """A plant at bus 17 pushes power out of bus 17 on line 17-18."""
    s = Screener(ieee39, Criteria(preexisting_policy="ignore"), reactive="voltage", next_limit=False)
    r = s.screen_bus("17")
    assert r.binding.element.startswith("Line 17-18") and r.binding.flow_from == "17"


# ---------------------------------------------------------------- PSS/E .raw import
DATA = __import__("pathlib").Path(__file__).parent / "data"


@pytest.fixture(scope="module")
def raw14():
    pytest.importorskip("pypowsybl")
    return load_network(str(DATA / "ieee14.raw"))


@pytest.fixture(scope="module")
def raw9():
    pytest.importorskip("pypowsybl")
    return load_network(str(DATA / "wscc9_3wxfr.raw"))


def test_raw_ratings_limits_and_import_check(raw14):
    # RATEA from the .raw file: lines 100 MVA at 69/138 kV, transformers 20, 20, 50, 50 MVA
    l12 = raw14.line.index[raw14.line.name == "line L-1-2-1"][0]
    assert raw14.line.at[l12, "max_i_ka"] == pytest.approx(100 / (math.sqrt(3) * 69), rel=1e-6)
    assert sorted(raw14.trafo.hc_rating_mva.round(6)) == [20.0, 20.0, 50.0, 50.0]
    g1 = raw14.gen.index[raw14.gen.name == "gen B1-G1"][0]
    assert (raw14.gen.at[g1, "min_p_mw"], raw14.gen.at[g1, "max_p_mw"]) == (50.0, 200.0)
    assert bool(raw14.gen.at[g1, "slack"])
    check = [n for n in raw14.hostcap_notes if n.startswith("Import check")]
    assert check and "matches" in check[0]


def test_raw_three_winding_and_unrated(raw9):
    star = raw9.bus.index[raw9.bus.name.astype(str).str.startswith("star ")]
    assert len(star) == 1 and not raw9.bus.at[star[0], "hc_candidate"] and not raw9.bus.at[star[0], "hc_monitor"]
    legs = raw9.trafo[raw9.trafo.name.str.contains("winding")]
    assert list(legs.hc_rating_mva.round(6)) == [100.0, 100.0, 100.0]
    assert any("no thermal rating" in n for n in raw9.hostcap_notes)
    from hostcap_screen.network import candidate_labels
    assert "star T-4-5-6-1" not in candidate_labels(raw9)


def test_raw_slack_generator_never_redispatched_or_tripped(raw14):
    s = Screener(raw14, Criteria(), reactive="unity", next_limit=False)
    slack = raw14.gen.index[raw14.gen.slack][0]
    assert slack not in s.gen_idx and ("gen", slack) not in s.contingencies
    assert any("Slack generator" in w for _, w in s.skipped)
    assert s.headroom == pytest.approx(105.0)          # (40-10)+(40-10)+(30-10)+(35-10)


def test_raw_wscc9_independent_recheck(raw9):
    """Bus 9 limit on the three-winding transformer, rebuilt by hand."""
    s = Screener(raw9, Criteria(), reactive="unity", next_limit=False)
    r = s.screen_bus("9")
    assert r.binding is not None and r.binding.kind == "thermal_trafo"
    t = int(r.binding.element_id.split(":")[1])

    def loading(p):
        n = load_network(str(DATA / "wscc9_3wxfr.raw"))
        movable = n.gen.index[~n.gen.slack]
        p0 = n.gen.loc[movable, "p_mw"]
        n.gen.loc[movable, "p_mw"] = p0 * (1 - p / p0.sum())   # proportional (all minimums are 0 here)
        pp.create_sgen(n, int(n.bus.index[n.bus.label == "9"][0]), p_mw=p, q_mvar=0.0)
        for part in r.binding.outage_id.split(","):             # a three-winding unit trips as a group
            k, i = part.split(":")
            getattr(n, k).at[int(i), "in_service"] = False
        pp.runpp(n, numba=False, enforce_q_lims=True)
        return n.res_trafo.at[t, "loading_percent"] * n.trafo.at[t, "sn_mva"] / n.trafo.at[t, "hc_rating_mva"]

    assert loading(r.capability_mw) <= 100.0 + 1e-6
    assert loading(r.capability_mw + 2.0) > 100.0


# ---- reactive limits, three-winding grouping, error handling, dashboard ----

def test_generator_q_limits_enforced_by_default(ieee39):
    on = Screener(ieee39, Criteria(), tol_mw=1.0, next_limit=False)
    off = Screener(ieee39, Criteria(), tol_mw=1.0, next_limit=False, enforce_q_limits=False)
    assert on.enforce_q and not off.enforce_q
    a, b = on.screen_bus("4").capability_mw, off.screen_bus("4").capability_mw
    assert a < b                                    # reactive-limited result is lower, never higher


def test_raw_three_winding_trips_as_one_element(raw9):
    s = Screener(raw9, Criteria(), next_limit=False)
    names = [s.state_name(c) for c in s.contingencies]
    groups = [n for n in names if n.startswith("Outage of three-winding transformer")]
    assert len(groups) == 1
    assert not any("winding" in n and "three-winding" not in n for n in names)   # no single-winding outages
    assert not any(sk.startswith("Outage of three-winding") for sk, _ in s.skipped)  # star bus is not islanding


def test_bad_bus_label_is_a_clear_error(ieee39):
    s = Screener(ieee39, Criteria())
    with pytest.raises(ValueError, match="not in the network"):
        s.screen_bus("999")


def test_criteria_file_with_bom_and_missing_file(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_bytes("\ufeffthermal_normal_pct: 95\n".encode("utf-8"))
    assert load_criteria(f).thermal_normal_pct == 95
    with pytest.raises(FileNotFoundError):
        load_criteria(tmp_path / "missing.yaml")
    g = tmp_path / "bad.yaml"
    g.write_text("thermal_normal_pct: [1, 2\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_criteria(g)


def test_cli_errors_are_one_line(tmp_path, capsys):
    rc = main(["run", "--buses", "999", "--out", str(tmp_path / "o")])
    err = capsys.readouterr().err
    assert rc == 2 and err.startswith("Error:") and "Traceback" not in err


def test_dashboard_theme_zoom_and_csv_guard(tmp_path, ieee39):
    s = Screener(ieee39, Criteria(), tol_mw=5.0, next_limit=False)
    out = tmp_path / "d.html"
    write_dashboard(out, s, [s.screen_bus("39")])
    html = out.read_text(encoding="utf-8")
    for token in ('data-theme="dark"', "hcs-theme", 'data-z="in"', 'data-z="fit"', "bfind", "selbar"):
        assert token in html
    assert r"!/^[-+]?\d+(\.\d+)?$/.test(v)" in html     # negative numbers are never prefixed in CSV
