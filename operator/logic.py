"""Pure decision logic for ShipSafe, kept free of Kubernetes calls so it is easy to unit test."""

from dataclasses import dataclass
from typing import Optional

DEFAULTS = {
    "app": "shortener",
    "steps": [10, 50, 100],
    "pauseSeconds": 60,
    "maxErrorRate": 2.0,      # percent
    "maxLatencyMs": 300,      # p95
    "minRequests": 20,        # per evaluation window
    "readyTimeoutSeconds": 120,
    "checkIntervalSeconds": 15,
    "env": [],
}

TERMINAL_PHASES = {"Promoted", "RolledBack", "Failed"}


@dataclass
class Health:
    requests: Optional[float]
    error_rate: Optional[float]   # percent
    p95_ms: Optional[float]


@dataclass
class Verdict:
    healthy: bool
    final: bool        # True when we have enough data to trust the verdict
    reason: str


def with_defaults(spec: dict) -> dict:
    merged = {**DEFAULTS, **{k: v for k, v in spec.items() if v is not None}}
    steps = sorted({int(s) for s in merged["steps"] if 0 < int(s) <= 100})
    if not steps or steps[-1] != 100:
        steps.append(100)
    merged["steps"] = steps
    return merged


def evaluate(h: Health, spec: dict, end_of_step: bool) -> Verdict:
    """Decide whether the canary is healthy.

    Mid-step we only fail fast on clear problems. At the end of a step we also
    require enough traffic to make a decision.
    """
    if h.error_rate is not None and h.error_rate > spec["maxErrorRate"]:
        return Verdict(False, True, f"error rate {h.error_rate:.1f}% > {spec['maxErrorRate']}%")
    if h.p95_ms is not None and h.p95_ms > spec["maxLatencyMs"]:
        return Verdict(False, True, f"p95 latency {h.p95_ms:.0f}ms > {spec['maxLatencyMs']}ms")

    if not end_of_step:
        return Verdict(True, False, "checking")

    if spec["minRequests"] > 0 and (h.requests is None or h.requests < spec["minRequests"]):
        got = 0 if h.requests is None else int(h.requests)
        return Verdict(False, True,
                       f"not enough canary traffic to judge ({got} < {spec['minRequests']} requests); "
                       "is the load generator running?")
    return Verdict(True, True, "healthy")


def route_rules(stable_svc: str, canary_svc: str, canary_weight: int, port: int = 80) -> list:
    """HTTPRoute rules that split traffic between the stable and canary Services."""
    return [{
        "backendRefs": [
            {"name": stable_svc, "port": port, "weight": 100 - canary_weight},
            {"name": canary_svc, "port": port, "weight": canary_weight},
        ]
    }]


def promql(version: str) -> dict:
    sel = f'version="{version}"'
    total = f"sum(rate(shipsafe_http_requests_total{{{sel}}}[1m]))"
    errors = f'(sum(rate(shipsafe_http_requests_total{{{sel},status=~"5.."}}[1m])) or vector(0))'
    return {
        "requests": f"sum(increase(shipsafe_http_requests_total{{{sel}}}[1m]))",
        "error_rate": f"100 * {errors} / {total}",
        "p95_ms": ("1000 * histogram_quantile(0.95, sum by (le) "
                   f"(rate(shipsafe_http_request_duration_seconds_bucket{{{sel}}}[1m])))"),
    }
