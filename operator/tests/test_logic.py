import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from logic import Health, evaluate, promql, route_rules, with_defaults  # noqa: E402

SPEC = with_defaults({"version": "v2", "image": "x"})


def test_defaults_and_steps_always_end_at_100():
    assert SPEC["steps"] == [10, 50, 100]
    assert with_defaults({"steps": [50, 10]})["steps"] == [10, 50, 100]
    assert with_defaults({"steps": [0, 150, 25]})["steps"] == [25, 100]


def test_healthy_canary_passes():
    v = evaluate(Health(requests=200, error_rate=0.5, p95_ms=40), SPEC, end_of_step=True)
    assert v.healthy and v.final


def test_high_error_rate_fails_fast_mid_step():
    v = evaluate(Health(requests=5, error_rate=30, p95_ms=40), SPEC, end_of_step=False)
    assert not v.healthy and "error rate" in v.reason


def test_slow_canary_fails():
    v = evaluate(Health(requests=200, error_rate=0, p95_ms=900), SPEC, end_of_step=True)
    assert not v.healthy and "latency" in v.reason


def test_no_traffic_fails_only_at_end_of_step():
    h = Health(requests=None, error_rate=None, p95_ms=None)
    assert evaluate(h, SPEC, end_of_step=False).healthy
    v = evaluate(h, SPEC, end_of_step=True)
    assert not v.healthy and "traffic" in v.reason


def test_min_requests_zero_skips_the_traffic_check():
    spec = with_defaults({"version": "v2", "image": "x", "minRequests": 0})
    v = evaluate(Health(requests=None, error_rate=None, p95_ms=None), spec, end_of_step=True)
    assert v.healthy


def test_route_weights_add_up_to_100():
    refs = route_rules("app-stable", "app-canary", 10)[0]["backendRefs"]
    assert [r["weight"] for r in refs] == [90, 10]


def test_promql_uses_version_label():
    q = promql("v2")
    assert all('version="v2"' in query for query in q.values())
