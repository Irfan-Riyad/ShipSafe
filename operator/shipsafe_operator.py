"""ShipSafe operator.

Watches SafeRelease resources. For each one it:
  1. starts the new version as a "canary" Deployment next to the stable one,
  2. shifts traffic step by step (e.g. 10% -> 50% -> 100%) by editing the
     Gateway API HTTPRoute weights,
  3. checks error rate and p95 latency in Prometheus during every step,
  4. promotes the new version to stable, or rolls back and records why.

Naming conventions (created by the Helm chart):
  stable Deployment  <app>             Service <app>-stable
  canary Deployment  <app>-canary      Service <app>-canary
  HTTPRoute          <app>
"""

import copy
import datetime as dt
import logging
import math
import os
import time

import kopf
import requests
from kubernetes import client, config
from kubernetes.client.rest import ApiException
from logic import TERMINAL_PHASES, Health, evaluate, promql, route_rules, with_defaults

GROUP, VERSION, PLURAL = "shipsafe.dev", "v1", "safereleases"
PROMETHEUS_URL = os.getenv(
    "PROMETHEUS_URL", "http://kube-prometheus-stack-prometheus.monitoring.svc:9090"
)

apps: client.AppsV1Api
custom: client.CustomObjectsApi


@kopf.on.startup()
def configure(settings: kopf.OperatorSettings, **_):
    global apps, custom
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()
    apps = client.AppsV1Api()
    custom = client.CustomObjectsApi()
    settings.posting.level = logging.INFO   # logger.info(...) also becomes a Kubernetes Event


# ---------------------------------------------------------------- helpers

def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def set_status(ns: str, name: str, **fields):
    try:
        custom.patch_namespaced_custom_object_status(
            GROUP, VERSION, ns, PLURAL, name, {"status": fields}
        )
    except ApiException as e:
        if e.status != 404:   # resource was deleted; nothing to update
            raise


def set_weight(ns: str, app: str, weight: int):
    custom.patch_namespaced_custom_object(
        "gateway.networking.k8s.io", "v1", ns, "httproutes", app,
        {"spec": {"rules": route_rules(f"{app}-stable", f"{app}-canary", weight)}},
    )


def prom_value(query: str):
    r = requests.get(f"{PROMETHEUS_URL}/api/v1/query", params={"query": query}, timeout=10)
    r.raise_for_status()
    result = r.json()["data"]["result"]
    if not result:
        return None
    value = float(result[0]["value"][1])
    return None if math.isnan(value) or math.isinf(value) else value


def canary_health(version: str) -> Health:
    q = promql(version)
    return Health(
        requests=prom_value(q["requests"]),
        error_rate=prom_value(q["error_rate"]),
        p95_ms=prom_value(q["p95_ms"]),
    )


def container_patch(container: dict, image: str, version: str, extra_env: list) -> dict:
    container["image"] = image
    env = [e for e in container.get("env", []) if e["name"] not in {"APP_VERSION", "BAD_MODE"}]
    env.append({"name": "APP_VERSION", "value": version})
    env.extend({"name": e["name"], "value": str(e["value"])} for e in extra_env)
    container["env"] = env
    return container


def create_canary(ns: str, spec: dict):
    app = spec["app"]
    stable = apps.read_namespaced_deployment(app, ns)
    template = client.ApiClient().sanitize_for_serialization(stable.spec.template)
    template = copy.deepcopy(template)
    template["metadata"]["labels"]["track"] = "canary"
    template["metadata"]["labels"]["version"] = spec["version"]
    container_patch(template["spec"]["containers"][0], spec["image"], spec["version"], spec["env"])

    body = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": f"{app}-canary", "labels": {"app": app, "track": "canary"}},
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": {"app": app, "track": "canary"}},
            "template": template,
        },
    }
    try:
        apps.create_namespaced_deployment(ns, body)
    except ApiException as e:
        if e.status != 409:
            raise
        apps.replace_namespaced_deployment(f"{app}-canary", ns, body)


def delete_canary(ns: str, app: str):
    try:
        apps.delete_namespaced_deployment(f"{app}-canary", ns)
    except ApiException as e:
        if e.status != 404:
            raise


def wait_ready(ns: str, name: str, timeout: int, stopped) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        d = apps.read_namespaced_deployment_status(name, ns)
        want = d.spec.replicas or 1
        caught_up = (d.status.observed_generation or 0) >= (d.metadata.generation or 0)
        if caught_up and (d.status.ready_replicas or 0) >= want \
                and (d.status.updated_replicas or 0) >= want:
            return True
        if stopped.wait(3):
            return False
    return False


def promote(ns: str, spec: dict, stopped) -> bool:
    app = spec["app"]
    stable = apps.read_namespaced_deployment(app, ns)
    containers = client.ApiClient().sanitize_for_serialization(stable.spec.template.spec.containers)
    container_patch(containers[0], spec["image"], spec["version"], spec["env"])
    apps.patch_namespaced_deployment(app, ns, {
        "spec": {"template": {
            "metadata": {"labels": {"version": spec["version"]}},
            "spec": {"containers": containers},
        }}
    })
    return wait_ready(ns, app, spec["readyTimeoutSeconds"], stopped)


def other_release_running(ns: str, app: str, me: str) -> bool:
    items = custom.list_namespaced_custom_object(GROUP, VERSION, ns, PLURAL)["items"]
    return any(
        i["metadata"]["name"] != me
        and i["spec"].get("app", "shortener") == app
        and i.get("status", {}).get("phase") == "Progressing"
        for i in items
    )


# ---------------------------------------------------------------- the rollout

@kopf.daemon(GROUP, VERSION, PLURAL, cancellation_timeout=30)
def rollout(spec, status, name, namespace, stopped, logger, **_):
    if (status or {}).get("phase") in TERMINAL_PHASES:
        return   # already finished; nothing to do after an operator restart

    s = with_defaults(dict(spec))
    app, ns = s["app"], namespace

    if other_release_running(ns, app, name):
        set_status(ns, name, phase="Failed", message="another SafeRelease for this app is in progress",
                   finishedAt=now())
        return

    def rollback(reason: str):
        logger.warning(f"Rolling back {s['version']}: {reason}")
        set_weight(ns, app, 0)
        delete_canary(ns, app)
        set_status(ns, name, phase="RolledBack", currentWeight=0, message=reason, finishedAt=now())

    set_status(ns, name, phase="Progressing", currentWeight=0,
               message="starting canary", startedAt=now())
    logger.info(f"Starting canary {s['version']} ({s['image']})")

    try:
        create_canary(ns, s)
        if not wait_ready(ns, f"{app}-canary", s["readyTimeoutSeconds"], stopped):
            if stopped:
                return rollback("release cancelled")
            return rollback(f"canary pods not ready after {s['readyTimeoutSeconds']}s")

        for weight in s["steps"]:
            if weight == 100:
                break
            set_weight(ns, app, weight)
            set_status(ns, name, currentWeight=weight, message=f"{weight}% of traffic on {s['version']}")
            logger.info(f"Shifted {weight}% of traffic to {s['version']}")

            step_end = time.monotonic() + s["pauseSeconds"]
            while True:
                remaining = step_end - time.monotonic()
                if stopped.wait(min(s["checkIntervalSeconds"], max(remaining, 0))):
                    return rollback("release cancelled")
                end_of_step = time.monotonic() >= step_end
                try:
                    health = canary_health(s["version"])
                except requests.RequestException as e:
                    if end_of_step:
                        return rollback(f"could not reach Prometheus: {e}")
                    logger.warning(f"Prometheus query failed, retrying: {e}")
                    continue
                verdict = evaluate(health, s, end_of_step)
                set_status(ns, name, lastCheck={
                    "requests": health.requests,
                    "errorRatePercent": health.error_rate,
                    "p95Ms": health.p95_ms,
                    "at": now(),
                })
                if not verdict.healthy:
                    return rollback(f"at {weight}% traffic: {verdict.reason}")
                if end_of_step:
                    break

        set_status(ns, name, message=f"promoting {s['version']} to stable")
        if not promote(ns, s, stopped):
            return rollback("stable Deployment did not become ready with the new version")
        set_weight(ns, app, 0)
        delete_canary(ns, app)
        set_status(ns, name, phase="Promoted", currentWeight=100,
                   message=f"{s['version']} is now stable", finishedAt=now())
        logger.info(f"Promoted {s['version']} to stable")

    except ApiException as e:
        logger.error(f"Kubernetes API error: {e.status} {e.reason}")
        try:
            rollback(f"Kubernetes API error: {e.status} {e.reason}")
        except ApiException:
            set_status(ns, name, phase="Failed", message="API error during rollback", finishedAt=now())
