import importlib
import sys
from pathlib import Path

import fakeredis
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def load_app(monkeypatch, **env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    from prometheus_client import REGISTRY
    if "main" in sys.modules:   # reloading re-registers metrics, so clear the old ones
        old = sys.modules["main"]
        for metric in (old.REQUESTS, old.LATENCY):
            REGISTRY.unregister(metric)
        main = importlib.reload(old)
    else:
        import main
    main.store = fakeredis.FakeRedis(decode_responses=True)
    return main


@pytest.fixture
def client(monkeypatch):
    main = load_app(monkeypatch, APP_VERSION="v-test", BAD_MODE="")
    return TestClient(main.app, follow_redirects=False)


def test_shorten_and_resolve(client):
    r = client.post("/shorten", json={"url": "https://example.com/page"})
    assert r.status_code == 201
    code = r.json()["code"]

    r = client.get(f"/{code}")
    assert r.status_code == 307
    assert r.headers["location"] == "https://example.com/page"
    assert r.headers["x-app-version"] == "v-test"


def test_unknown_code_is_404(client):
    assert client.get("/nope").status_code == 404


def test_rejects_invalid_url(client):
    assert client.post("/shorten", json={"url": "not a url"}).status_code == 422


def test_health_and_ready(client):
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200


def test_metrics_have_version_label(client):
    client.get("/")
    body = client.get("/metrics").text
    assert 'shipsafe_http_requests_total{method="GET",path="/",status="200",version="v-test"}' in body


def test_error_mode_returns_some_500s(monkeypatch):
    main = load_app(monkeypatch, APP_VERSION="v-bad", BAD_MODE="errors")
    client = TestClient(main.app)
    statuses = [client.get("/").status_code for _ in range(200)]
    assert 500 in statuses and 200 in statuses
