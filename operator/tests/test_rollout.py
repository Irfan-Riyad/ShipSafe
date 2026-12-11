"""Runs the full rollout loop against fake Kubernetes and Prometheus clients."""

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shipsafe_operator as op  # noqa: E402
from logic import Health  # noqa: E402


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t


class FakeStopped:
    def __init__(self, clock):
        self.clock = clock

    def wait(self, seconds):
        self.clock.t += seconds or 1
        return False

    def __bool__(self):
        return False


def ready_deployment():
    d = MagicMock()
    d.spec.replicas = 1
    d.metadata.generation = 2
    d.status.observed_generation = 2
    d.status.ready_replicas = 1
    d.status.updated_replicas = 1
    return d


@pytest.fixture
def env(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(op.time, "monotonic", clock.monotonic)
    apps, custom = MagicMock(), MagicMock()
    apps.read_namespaced_deployment_status.return_value = ready_deployment()
    custom.list_namespaced_custom_object.return_value = {"items": []}
    monkeypatch.setattr(op, "apps", apps, raising=False)
    monkeypatch.setattr(op, "custom", custom, raising=False)
    monkeypatch.setattr(op, "create_canary", MagicMock())
    stable = MagicMock()
    monkeypatch.setattr(op.client, "ApiClient", lambda: MagicMock(
        sanitize_for_serialization=lambda obj: [{"name": "app", "image": "old", "env": []}]))
    apps.read_namespaced_deployment.return_value = stable
    return apps, custom, FakeStopped(clock)


def run(env, monkeypatch, health):
    apps, custom, stopped = env
    monkeypatch.setattr(op, "canary_health", lambda version: health)
    op.rollout(spec={"version": "v2", "image": "img:v2", "pauseSeconds": 60},
               status={}, name="r", namespace="default", stopped=stopped, logger=MagicMock())
    statuses = [c.args[-1]["status"] for c in custom.patch_namespaced_custom_object_status.call_args_list]
    weights = [c.args[-1]["spec"]["rules"][0]["backendRefs"][1]["weight"]
               for c in custom.patch_namespaced_custom_object.call_args_list]
    return statuses, weights


def test_healthy_release_is_promoted(env, monkeypatch):
    statuses, weights = run(env, monkeypatch, Health(requests=500, error_rate=0.1, p95_ms=30))
    assert statuses[-1]["phase"] == "Promoted"
    assert weights == [10, 50, 0]           # step 10, step 50, then reset after promotion
    env[0].patch_namespaced_deployment.assert_called_once()


def test_erroring_release_is_rolled_back(env, monkeypatch):
    statuses, weights = run(env, monkeypatch, Health(requests=500, error_rate=30, p95_ms=30))
    assert statuses[-1]["phase"] == "RolledBack"
    assert "error rate" in statuses[-1]["message"]
    assert weights == [10, 0]
    env[0].patch_namespaced_deployment.assert_not_called()


def test_no_traffic_is_rolled_back(env, monkeypatch):
    statuses, _ = run(env, monkeypatch, Health(requests=None, error_rate=None, p95_ms=None))
    assert statuses[-1]["phase"] == "RolledBack"
    assert "traffic" in statuses[-1]["message"]


def test_finished_release_is_left_alone(env, monkeypatch):
    _, custom, stopped = env
    op.rollout(spec={"version": "v2", "image": "x"}, status={"phase": "Promoted"},
               name="r", namespace="default", stopped=stopped, logger=MagicMock())
    custom.patch_namespaced_custom_object_status.assert_not_called()
