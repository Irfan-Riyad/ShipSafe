#!/usr/bin/env bash
# Take Redis down for 30s. Watch: readiness probes fail, pods drop out of the
# Service, the error-rate alert fires in Prometheus. Then Redis comes back.
set -euo pipefail
echo "[$(date +%T)] scaling redis to 0"
kubectl scale deployment shortener-redis --replicas=0
sleep 30
kubectl get pods -l app=shortener
echo "[$(date +%T)] restoring redis"
kubectl scale deployment shortener-redis --replicas=1
kubectl rollout status deployment shortener-redis
