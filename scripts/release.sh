#!/usr/bin/env bash
# Create a SafeRelease for an image and wait until the operator promotes it or rolls it back.
# CI/CD runs this after it pushes an image; you can run it by hand too.
#
# Usage:  scripts/release.sh <version> <image>
#   e.g.  scripts/release.sh v6 shortener:dev
#
# Optional environment variables:
#   NAME            SafeRelease name (default: release-<version>)
#   NAMESPACE       namespace of the app (default: the current kubectl namespace)
#   PAUSE_SECONDS   how long each traffic step is watched (default: 60, minimum 20)
#   MIN_REQUESTS    canary requests per minute needed to judge a step (default: 20)
#   BAD_MODE        demo only: errors | slow | crash, to release a deliberately broken version
#   TIMEOUT         seconds to wait for a result (default: 900)
#
# Exit code: 0 = Promoted, 1 = RolledBack or Failed, 2 = no result before TIMEOUT.
set -euo pipefail

usage="usage: scripts/release.sh <version> <image>"
version=${1:?$usage}
image=${2:?$usage}
name=${NAME:-release-$(printf '%s' "$version" | tr '[:upper:]' '[:lower:]' | tr '._' '--')}
ns=${NAMESPACE:-$(kubectl config view --minify -o jsonpath='{..namespace}')}
ns=${ns:-default}

env_block=""
if [[ -n "${BAD_MODE:-}" ]]; then
  env_block="  env:
    - {name: BAD_MODE, value: \"${BAD_MODE}\"}"
fi

# Re-running a pipeline reuses the name: replace a release that already finished.
phase=$(kubectl get saferelease "$name" -n "$ns" -o jsonpath='{.status.phase}' 2>/dev/null || true)
case "$phase" in
  Promoted | RolledBack | Failed)
    echo "SafeRelease $name already finished ($phase); replacing it"
    kubectl delete saferelease "$name" -n "$ns" --wait=true
    ;;
  Progressing)
    echo "SafeRelease $name is already in progress; waiting for it"
    ;;
esac

kubectl apply -n "$ns" -f - <<EOF
apiVersion: shipsafe.dev/v1
kind: SafeRelease
metadata:
  name: ${name}
spec:
  version: "${version}"
  image: "${image}"
  pauseSeconds: ${PAUSE_SECONDS:-60}
  minRequests: ${MIN_REQUESTS:-20}
${env_block}
EOF

deadline=$((SECONDS + ${TIMEOUT:-900}))
last=""
while ((SECONDS < deadline)); do
  state=$(kubectl get saferelease "$name" -n "$ns" \
    -o jsonpath='{.status.phase}|{.status.currentWeight}|{.status.message}' 2>/dev/null || true)
  IFS='|' read -r phase weight message <<<"$state"
  if [[ "$state" != "$last" && -n "$phase" ]]; then
    echo "[$(date +%T)] ${phase} (canary weight ${weight:-0}%): ${message}"
    last=$state
  fi
  case "$phase" in
    Promoted) exit 0 ;;
    RolledBack | Failed) exit 1 ;;
  esac
  sleep 5
done

echo "No result after ${TIMEOUT:-900}s; see: kubectl describe saferelease $name" >&2
exit 2
