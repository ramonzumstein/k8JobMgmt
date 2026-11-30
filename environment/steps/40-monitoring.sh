#!/usr/bin/env bash
source "$(dirname "$0")/../lib.sh"

log "kube-prometheus-stack chart $KUBE_PROMETHEUS_STACK_CHART_VERSION (grafana=$GRAFANA)"
helm upgrade --install kube-prometheus-stack kube-prometheus-stack \
  --repo https://prometheus-community.github.io/helm-charts \
  --version "$KUBE_PROMETHEUS_STACK_CHART_VERSION" \
  --namespace monitoring \
  -f "$ROOT/environment/monitoring-values.yaml" \
  --set grafana.enabled="$GRAFANA" \
  --wait --timeout 10m
