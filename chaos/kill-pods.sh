#!/usr/bin/env bash
# Delete a random stable app pod every 20s. Kubernetes should replace it,
# and the loadgen should keep working (2 replicas behind the Service).
set -euo pipefail
ROUNDS=${1:-5}
for i in $(seq 1 "$ROUNDS"); do
  pod=$(kubectl get pods -l app=shortener,track=stable -o name | shuf -n 1)
  echo "[$(date +%T)] round $i/$ROUNDS: deleting $pod"
  kubectl delete "$pod" --wait=false
  sleep 20
  kubectl get pods -l app=shortener
done
