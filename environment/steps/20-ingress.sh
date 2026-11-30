#!/usr/bin/env bash
source "$(dirname "$0")/../lib.sh"

log "NGINX Ingress Controller chart $NGINX_INGRESS_CHART_VERSION"
helm upgrade --install nginx-ingress oci://ghcr.io/nginx/charts/nginx-ingress \
  --version "$NGINX_INGRESS_CHART_VERSION" \
  --namespace nginx-ingress --create-namespace \
  -f "$ROOT/environment/ingress-values.yaml" \
  --wait --timeout 5m
