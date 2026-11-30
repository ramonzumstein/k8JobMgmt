#!/usr/bin/env bash
# Lint the chart. Validate rendered manifests against Kubernetes API schemas.
# Schema version is the Kubernetes version of the Kind nodes.
# Needs helm and kubeconform on PATH. First run needs internet (schema download).
# shellcheck source=environment/lib.sh
source "$(dirname "$0")/../../environment/lib.sh"
need helm
need kubeconform

# KIND_NODE_IMAGE is kindest/node:v1.35.8@sha256:... The version sits between ":v" and "@".
K8S_VERSION="${KIND_NODE_IMAGE#*:v}"
K8S_VERSION="${K8S_VERSION%%@*}"
CHART="$ROOT/helm/job-api"

# check <label> [helm args...]: lint and validate one set of values.
# -ignore-missing-schemas skips kinds without a schema (custom resources, for example ServiceMonitor).
# The summary line counts skipped objects.
check() {
  local label="$1"
  shift
  log "helm lint --strict ($label)"
  helm lint --strict "$CHART" "$@"
  log "kubeconform $K8S_VERSION ($label)"
  helm template job-api "$CHART" --namespace "$NAMESPACE" "$@" |
    kubeconform -strict -ignore-missing-schemas -kubernetes-version "$K8S_VERSION" -summary
}

check "default values"
check "optional objects off" \
  --set ingress.enabled=false --set podDisruptionBudget.enabled=false \
  --set networkPolicy.enabled=false --set resourceQuota.enabled=false
check "custom values" \
  --set replicaCount=3 --set image.repository=registry.test/api --set-string image.tag=123456789012 \
  --set ingress.host=api.example.test --set ingress.className= --set ingress.tls.enabled=true \
  --set s3.endpoint=https://s3.example.test --set s3.existingSecret=other-secret \
  --set job.ttlSecondsAfterFinished=1000000 --set podDisruptionBudget.minAvailable=50%

log "Chart is valid"
