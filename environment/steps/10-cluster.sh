#!/usr/bin/env bash
source "$(dirname "$0")/../lib.sh"
for tool in docker kind kubectl helm openssl curl; do need "$tool"; done

log "Kind cluster '$CLUSTER_NAME'"
if kind get clusters 2>/dev/null | grep -qx "$CLUSTER_NAME"; then
  echo "cluster already exists, skipping creation"
else
  render "$ROOT/environment/kind-config.tmpl.yaml" | kind create cluster --config -
fi
kubectl config use-context "kind-$CLUSTER_NAME" >/dev/null

log "Registry mirror"
"$ROOT/environment/registry-mirror.sh"

log "Namespaces"
for ns in "$NAMESPACE" monitoring "$STORAGE_NAMESPACE" "$USERS_NAMESPACE"; do
  kubectl create namespace "$ns" --dry-run=client -o yaml | kubectl apply -f -
done
# Pod Security "restricted" for the API and the Jobs (D6). Admission rejects any pod that
# runs as root, keeps capabilities, mounts host paths or allows privilege escalation.
# SeaweedFS lives in its own namespace because its image runs as root.
kubectl label namespace "$NAMESPACE" --overwrite \
  pod-security.kubernetes.io/enforce=restricted \
  pod-security.kubernetes.io/enforce-version=latest \
  pod-security.kubernetes.io/warn=restricted \
  pod-security.kubernetes.io/audit=restricted
# SeaweedFS runs as root (its image default), which "restricted" forbids. "baseline" still
# rejects privileged pods, host namespaces and host paths there.
kubectl label namespace "$STORAGE_NAMESPACE" --overwrite \
  pod-security.kubernetes.io/enforce=baseline \
  pod-security.kubernetes.io/enforce-version=latest \
  pod-security.kubernetes.io/warn=restricted
