# ShipSafe - common commands. Run them from the repo root (Linux, macOS, or WSL2 on Windows).
CLUSTER      := shipsafe
EG_VERSION   := v1.8.1
LOKI_VERSION  := 6.55.0
ALLOY_VERSION := 1.16.1
APP_IMAGE    := shortener:dev
OP_IMAGE     := shipsafe-operator:dev

.PHONY: help setup cluster gateway monitoring logging build load deploy forward loadgen grafana \
        grafana-password prometheus logs release-good release-errors release-slow release-crash status reset test clean

help:            ## Show this help
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

setup: cluster gateway monitoring logging build load deploy  ## Everything, start to finish (~12 min)

cluster:         ## Create the local kind cluster
	kind create cluster --config scripts/kind-config.yaml

gateway:         ## Install Envoy Gateway (Gateway API controller)
	helm install eg oci://docker.io/envoyproxy/gateway-helm --version $(EG_VERSION) \
	  -n envoy-gateway-system --create-namespace
	kubectl wait --timeout=5m -n envoy-gateway-system deployment/envoy-gateway --for=condition=Available

monitoring:      ## Install Prometheus + Grafana (kube-prometheus-stack)
	kubectl create namespace monitoring --dry-run=client -o yaml | kubectl apply -f -
	@# Grafana's admin password lives in a Secret with a random value, not on a command line.
	@kubectl -n monitoring get secret grafana-admin >/dev/null 2>&1 || \
	  kubectl -n monitoring create secret generic grafana-admin \
	    --from-literal=admin-user=admin \
	    --from-literal=admin-password="$$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')"
	helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
	helm repo update
	helm upgrade --install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
	  -n monitoring -f deploy/monitoring-values.yaml --wait --timeout 10m

logging:         ## Install Loki (log store) + Alloy (log shipper)
	helm repo add grafana https://grafana.github.io/helm-charts
	helm repo update
	helm upgrade --install loki grafana/loki --version $(LOKI_VERSION) \
	  -n logging --create-namespace -f deploy/loki-values.yaml --wait --timeout 10m
	helm upgrade --install alloy grafana/alloy --version $(ALLOY_VERSION) \
	  -n logging -f deploy/alloy-values.yaml --wait --timeout 5m

build:           ## Build the app and operator images
	docker build -t $(APP_IMAGE) app
	docker build -t $(OP_IMAGE) operator

load:            ## Copy the images into the kind cluster
	kind load docker-image $(APP_IMAGE) $(OP_IMAGE) --name $(CLUSTER)

deploy:          ## Install/upgrade the ShipSafe Helm chart
	helm upgrade --install shipsafe helm/shipsafe --wait --timeout 5m

forward:         ## Expose the gateway on http://localhost:8080 (keep this running)
	@svc=$$(kubectl get svc -n envoy-gateway-system \
	  -l gateway.envoyproxy.io/owning-gateway-name=shipsafe-gw -o jsonpath='{.items[0].metadata.name}'); \
	echo "Forwarding $$svc -> http://localhost:8080"; \
	kubectl port-forward -n envoy-gateway-system svc/$$svc 8080:80

loadgen:         ## Send steady traffic and print the version split
	python3 scripts/loadgen.py --rps 10

grafana:         ## Open Grafana on http://localhost:3000 (user admin, see grafana-password)
	@echo "Grafana login: admin / $$(kubectl -n monitoring get secret grafana-admin \
	  -o jsonpath='{.data.admin-password}' | base64 -d)"
	kubectl port-forward -n monitoring svc/kube-prometheus-stack-grafana 3000:80

grafana-password: ## Print the Grafana admin password
	@kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d; echo

prometheus:      ## Open Prometheus on http://localhost:9090
	kubectl port-forward -n monitoring svc/kube-prometheus-stack-prometheus 9090:9090

logs:            ## Print recent failed requests from Loki (needs `make logging`)
	python3 scripts/loki-query.py '{app="shortener"} | json | status >= 500'

release-good:    ## Release v2 (healthy) -> should be Promoted
	kubectl apply -f examples/v2-good.yaml
release-errors:  ## Release v3 (returns errors) -> should be RolledBack
	kubectl apply -f examples/v3-errors.yaml
release-slow:    ## Release v4 (slow) -> should be RolledBack
	kubectl apply -f examples/v4-slow.yaml
release-crash:   ## Release v5 (crashes) -> should be RolledBack
	kubectl apply -f examples/v5-crash.yaml

status:          ## Watch releases live
	kubectl get safereleases -w

reset:           ## Delete all releases and put the app back on v1
	kubectl delete safereleases --all
	kubectl delete deployment shortener-canary --ignore-not-found
	helm upgrade shipsafe helm/shipsafe --reuse-values --wait

test:            ## Run unit tests
	cd app && python3 -m pytest -q
	cd operator && python3 -m pytest -q

clean:           ## Delete the whole cluster
	kind delete cluster --name $(CLUSTER)
