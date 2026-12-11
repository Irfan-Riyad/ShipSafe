# ShipSafe 🚦 – safe releases on Kubernetes

ShipSafe releases new versions of an app **gradually** and **rolls back on its own** if the new
version misbehaves. It is a small, from-scratch version of tools like Argo Rollouts and Flagger.

```
                 ┌────────────── SafeRelease (custom resource) ──────────────┐
                 │ version: v2   steps: [10, 50, 100]   maxErrorRate: 2%     │
                 └─────────────────────────────┬─────────────────────────────┘
                                               │ watches
                                     ┌─────────▼─────────┐   queries   ┌────────────┐
                                     │ ShipSafe operator │────────────▶│ Prometheus │
                                     │   (Python, Kopf)  │             └─────▲──────┘
                                     └───┬──────────┬────┘                   │ scrapes /metrics
                    edits weights        │          │ creates / promotes     │
   users ──▶ Envoy Gateway ──▶ HTTPRoute ◀┘          ▼                        │
                               90% │ 10%   ┌──────────────────┐              │
                                   │  └───▶│ shortener-canary │──────────────┤
                                   ▼       └──────────────────┘              │
                        ┌──────────────────┐                                 │
                        │ shortener (v1)   │─────────────────────────────────┘
                        └────────┬─────────┘
                                 ▼
                              Redis
```

## What it shows

| Skill | Where |
|---|---|
| Docker | Multi-stage, non-root images in `app/` and `operator/` |
| Kubernetes | Deployments, Services, ConfigMap, Secrets, probes, resource limits, RBAC – `helm/shipsafe/templates/` |
| Secrets | Redis password and Grafana admin password are random values kept in Kubernetes Secrets – `templates/secrets.yaml`, `make monitoring` |
| Helm | The whole stack is one chart – `helm/shipsafe/` |
| **Custom Resource Definitions** | `SafeRelease` CRD + a Python operator (Kopf) – `helm/shipsafe/crds/`, `operator/` |
| Ingress (Gateway API) | Envoy Gateway + HTTPRoute weights split traffic between versions – `templates/gateway.yaml`. Gateway API is the successor to Ingress; plain Ingress has no standard way to set traffic weights. |
| CI/CD | GitHub Actions: lint, tests, a kind cluster where the pipeline creates SafeReleases (a good build must be promoted, a broken one rolled back), images pushed to GHCR/ECR, then a SafeRelease on EKS – `.github/workflows/ci.yml`, `scripts/release.sh` |
| Monitoring | Prometheus metrics, PodMonitor, alert rules, Grafana dashboard – `helm/shipsafe/templates/monitoring.yaml` |
| Logging | JSON logs from the app, collected by Grafana Alloy into **Loki**, shown in Grafana; operator decisions also as Kubernetes Events – `deploy/loki-values.yaml`, `deploy/alloy-values.yaml` |
| Incident response | Bad releases, chaos scripts, postmortem template – `examples/`, `chaos/`, `docs/` |
| AWS (optional) | Images on ECR, an EKS cluster with eksctl, GitHub OIDC sign-in – `docs/aws-eks.md` |

---

## 1. What you need

**Computer:** 8 GB RAM minimum (16 GB is comfortable). Prometheus, Grafana and Loki use most of it.

| Tool | Why | Install |
|---|---|---|
| **Docker** | Builds images; kind runs the cluster inside Docker | Windows/macOS: [Docker Desktop](https://www.docker.com/products/docker-desktop/) · Linux: Docker Engine |
| **kind** | Local Kubernetes cluster | https://kind.sigs.k8s.io/docs/user/quick-start/#installation |
| **kubectl** | Talks to the cluster | https://kubernetes.io/docs/tasks/tools/ |
| **Helm** | Installs charts | https://helm.sh/docs/intro/install/ |
| **make, git, Python 3.10+** | Commands and the load generator | Usually already installed on Linux/macOS/WSL |

**On Windows:** use **WSL2 with Ubuntu** and run every command inside the Ubuntu terminal.
1. In PowerShell (as admin): `wsl --install -d Ubuntu`, then restart.
2. Install Docker Desktop and turn on *Settings → Resources → WSL integration → Ubuntu*.
3. In Docker Desktop, give it at least 6 GB of memory.
4. Inside Ubuntu: `sudo apt update && sudo apt install -y make git python3`, then install kind, kubectl and Helm with their Linux instructions.

Check everything works:
```bash
docker version && kind version && kubectl version --client && helm version
```

---

## 2. Run it (about 12 minutes)

```bash
git clone https://github.com/<you>/shipsafe.git && cd shipsafe
make setup
```

`make setup` runs these steps (you can also run them one by one):

| Step | What it does |
|---|---|
| `make cluster` | Creates a kind cluster called `shipsafe` |
| `make gateway` | Installs Envoy Gateway (Gateway API) |
| `make monitoring` | Installs Prometheus + Grafana (slowest step); Grafana's password goes into a Secret |
| `make logging` | Installs Loki (stores logs) and Grafana Alloy (collects every pod's logs) |
| `make build` | Builds the app and operator images |
| `make load` | Copies the images into the cluster |
| `make deploy` | Installs the ShipSafe Helm chart |

Check it's running:
```bash
kubectl get pods            # shortener x2, shortener-redis, shipsafe-operator: all Running
kubectl get pods -n logging # loki-0 and one alloy pod per node: Running
kubectl get crd safereleases.shipsafe.dev
```

---

## 3. The demo

Open **four terminals** in the repo folder:

| Terminal | Command | What you'll see |
|---|---|---|
| 1 | `make forward` | Gateway on http://localhost:8080 (leave it running) |
| 2 | `make loadgen` | Traffic split by version, every 5s |
| 3 | `make status` | Release phase, traffic weight and reason, live |
| 4 | `make grafana` | Prints the login, then Grafana on http://localhost:3000 → Dashboards → **ShipSafe releases** |

Then, in a fifth terminal:

**A good release**
```bash
make release-good
```
Terminal 2 shows `v1: 90% | v2: 10%`, then `50/50`, then all `v2`.
Terminal 3 ends with `Promoted`. Takes about 2–3 minutes.

**Bad releases** (run `make reset` between each one)
```bash
make release-errors   # ~30% of requests fail -> RolledBack: "error rate ... > 2%"
make release-slow     # p95 latency 600-1000ms -> RolledBack: "p95 latency ... > 300ms"
make release-crash    # pods never start       -> RolledBack: "canary pods not ready"
```
Only ~10% of users ever see the bad version, and only for a short time.

See why a release was rolled back:
```bash
kubectl describe saferelease release-v3-errors   # status + events from the operator
kubectl logs deployment/shipsafe-operator
```

**Logs (Loki)**

The **ShipSafe releases** dashboard has two log panels: failed requests (with the version that
served them) and the operator's decisions. To search all logs, open Grafana → **Explore** →
data source **Loki** and try:

```
{app="shortener", version="v3"} | json | status >= 500        # failed requests from v3
{app="shipsafe-operator"} |= "Rolling back"                   # every rollback and its reason
sum by (version) (count_over_time({app="shortener"} | json | status >= 500 [1m]))
```

From the terminal: `make logs` prints recent failed requests, or run
`python3 scripts/loki-query.py '<LogQL query>' --minutes 30`.

**Chaos tests**
```bash
chaos/kill-pods.sh      # deletes app pods; Kubernetes replaces them
chaos/redis-outage.sh   # takes Redis down for 30s; watch readiness probes and alerts
```
Watch alerts in Prometheus: `make prometheus` → http://localhost:9090/alerts

---

## 4. Writing your own release

```yaml
apiVersion: shipsafe.dev/v1
kind: SafeRelease
metadata:
  name: release-v6
spec:
  version: v6                 # label used in metrics
  image: shortener:dev        # or ghcr.io/<you>/shortener:<sha> from CI
  steps: [10, 25, 50, 100]    # % of traffic at each step
  pauseSeconds: 60            # how long each step is watched
  maxErrorRate: 2             # % of 5xx responses allowed
  maxLatencyMs: 300           # p95 latency allowed
  minRequests: 20             # traffic needed per minute to judge a step
```

`kubectl get sr` shows all releases (`sr` is the short name).

Or let the script write it and wait for the result (this is what CI/CD runs):
```bash
scripts/release.sh v6 shortener:dev                   # exit 0 = Promoted, 1 = RolledBack
BAD_MODE=errors scripts/release.sh v7 shortener:dev   # a deliberately broken release
```

**How the operator decides** (`operator/shipsafe_operator.py`):
1. Copies the stable Deployment into `shortener-canary` with the new image and waits for it to be ready.
2. For each step, sets the HTTPRoute weights (for example 90/10) and checks Prometheus every 15s.
3. If the error rate or p95 latency goes over the limit, it rolls back at once: weight 0, canary deleted, reason saved.
4. If a step finishes with too little traffic to judge, it also rolls back. Safe by default.
5. After the last step, it updates the stable Deployment to the new version and removes the canary.

---

## 5. CI/CD

Push the repo to GitHub and the workflow runs on every push:

1. **test** – ruff and shellcheck lint, app tests, operator tests (including a full simulated rollout), `helm lint`
2. **e2e** – builds the images and starts a kind cluster inside GitHub Actions with Envoy Gateway,
   Prometheus and the chart. It sends traffic, then the pipeline **creates SafeReleases**
   with `scripts/release.sh`:
   - the new build must end `Promoted`,
   - the same build with `BAD_MODE=errors` must end `RolledBack`, with the canary removed.

   If the operator gets either decision wrong, the pipeline fails.
3. **publish** (main branch only) – pushes `shortener` and `shipsafe-operator` images tagged with
   the commit SHA to GitHub Container Registry (`ghcr.io/<you>/...`), and to Amazon ECR when AWS is configured
4. **release** (main branch only, when an EKS cluster is configured) – creates a `SafeRelease` for
   the new ECR image on EKS and waits. The run fails if the release is rolled back.

Without AWS, steps 3 and 4 only push to GHCR. The images appear under your GitHub profile → *Packages*.

---

## 6. Optional: AWS

Step-by-step guide: **[docs/aws-eks.md](docs/aws-eks.md)**. In short:

- images go to **ECR**, and the cluster is **EKS**, created with `eksctl -f deploy/eks-cluster.yaml`
- the same `make gateway monitoring logging` and Helm chart, with ECR image repositories
- GitHub Actions signs in with OIDC (no stored AWS keys), pushes to ECR and creates a
  `SafeRelease` on EKS for every push to `main`

**EKS costs money every hour, so delete it when you're done.** Local kind is enough for the project.

---

## Project layout

```
app/                     URL shortener (FastAPI + Redis), Dockerfile, tests
operator/                SafeRelease operator (Kopf), Dockerfile, tests
helm/shipsafe/           Helm chart: app, Redis, Secrets, gateway, monitoring, operator, CRD
deploy/                  Values for Prometheus/Grafana, Loki and Alloy; eksctl cluster config
examples/                Good and bad SafeRelease examples
chaos/                   Failure scripts
scripts/                 kind config, load generator, release script, Loki query helper
docs/                    Postmortem template, AWS (ECR + EKS) guide
.github/workflows/       CI/CD
```

## Known limits

- Runs one release per app at a time.
- `helm upgrade` resets the stable image to `values.yaml`. After a promotion, update `app.version` and
  `app.image.tag` in `values.yaml` to match, or use `make reset` to go back to v1.
- Local demo releases reuse one image and change behaviour with `BAD_MODE`. In real use, each version
  is a new image built by CI.
