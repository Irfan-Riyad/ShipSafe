"""ShipSafe demo app: a small URL shortener.

Every request is counted in Prometheus metrics, labelled with the app
version, so the ShipSafe operator can compare a new (canary) version
against the stable one.

BAD_MODE lets you simulate a broken release without writing new code:
  errors -> about 30% of requests return HTTP 500
  slow   -> every request takes 0.6-1.0 seconds
  crash  -> the process exits on startup (CrashLoopBackOff)
"""

import asyncio
import json
import logging
import os
import random
import secrets
import sys
import time

import redis
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, HttpUrl

APP_VERSION = os.getenv("APP_VERSION", "dev")
BAD_MODE = os.getenv("BAD_MODE", "").lower()
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
REDIS_PASSWORD = os.getenv("REDIS_PASSWORD") or None   # from a Kubernetes Secret


class JsonFormatter(logging.Formatter):
    def format(self, record):
        payload = {
            "ts": self.formatTime(record),
            "level": record.levelname,
            "msg": record.getMessage(),
            "version": APP_VERSION,
        }
        payload.update(getattr(record, "extra_fields", {}))
        return json.dumps(payload)


handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(JsonFormatter())
log = logging.getLogger("shortener")
log.addHandler(handler)
log.setLevel(logging.INFO)

if BAD_MODE == "crash":
    log.error("BAD_MODE=crash: exiting on startup")
    sys.exit(1)

REQUESTS = Counter(
    "shipsafe_http_requests_total",
    "HTTP requests handled",
    ["version", "method", "path", "status"],
)
LATENCY = Histogram(
    "shipsafe_http_request_duration_seconds",
    "HTTP request latency in seconds",
    ["version", "path"],
)

SKIP_METRICS = {"/metrics", "/healthz", "/readyz"}

app = FastAPI(title="ShipSafe shortener", version=APP_VERSION)
store = redis.Redis.from_url(REDIS_URL, password=REDIS_PASSWORD, decode_responses=True)


def route_label(request: Request) -> str:
    # Use the route template ("/{code}") so codes don't blow up label cardinality.
    route = request.scope.get("route")
    return getattr(route, "path", "unmatched")


@app.middleware("http")
async def observe(request: Request, call_next):
    start = time.perf_counter()

    if BAD_MODE == "slow" and request.url.path not in SKIP_METRICS:
        await asyncio.sleep(random.uniform(0.6, 1.0))

    if BAD_MODE == "errors" and request.url.path not in SKIP_METRICS and random.random() < 0.3:
        response = Response("simulated failure", status_code=500)
    else:
        try:
            response = await call_next(request)
        except Exception:  # unexpected error -> count it as a 500
            log.exception("unhandled error")
            response = Response("internal error", status_code=500)

    response.headers["X-App-Version"] = APP_VERSION
    if request.url.path not in SKIP_METRICS:
        path = route_label(request)
        elapsed = time.perf_counter() - start
        REQUESTS.labels(APP_VERSION, request.method, path, str(response.status_code)).inc()
        LATENCY.labels(APP_VERSION, path).observe(elapsed)
        log.info(
            "request",
            extra={"extra_fields": {
                "method": request.method,
                "path": path,
                "status": response.status_code,
                "ms": round(elapsed * 1000, 1),
            }},
        )
    return response


class ShortenIn(BaseModel):
    url: HttpUrl


@app.get("/")
def index():
    return {"service": "shipsafe-shortener", "version": APP_VERSION}


@app.post("/shorten", status_code=201)
def shorten(body: ShortenIn):
    code = secrets.token_urlsafe(5)
    store.set(f"code:{code}", str(body.url))
    return {"code": code, "url": str(body.url)}


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz():
    try:
        store.ping()
    except redis.RedisError:
        raise HTTPException(status_code=503, detail="redis unavailable") from None
    return {"status": "ready"}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/{code}")
def resolve(code: str):
    url = store.get(f"code:{code}")
    if url is None:
        raise HTTPException(status_code=404, detail="unknown code")
    return RedirectResponse(url, status_code=307)
