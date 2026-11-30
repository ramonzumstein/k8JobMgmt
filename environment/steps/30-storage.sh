#!/usr/bin/env bash
source "$(dirname "$0")/../lib.sh"

# Clusters made before SeaweedFS got its own namespace ran it in the namespace of the Jobs.
# Remove that copy and its Secrets. The artifacts in it are lost (local data only).
if kubectl -n "$NAMESPACE" get deploy/seaweedfs >/dev/null 2>&1; then
  log "Moving SeaweedFS from namespace $NAMESPACE to $STORAGE_NAMESPACE"
  echo "WARNING: the artifacts stored in the old SeaweedFS in $NAMESPACE are deleted."
  kubectl -n "$NAMESPACE" delete deploy/seaweedfs svc/seaweedfs job/create-bucket \
    --ignore-not-found --wait=true
  kubectl -n "$NAMESPACE" delete pvc/seaweedfs-data --ignore-not-found --wait=false
  kubectl -n "$NAMESPACE" delete secret seaweedfs-s3-config s3-admin-credentials \
    --ignore-not-found
fi

log "Secrets"
config_uid() {
  kubectl -n "$STORAGE_NAMESPACE" get secret seaweedfs-s3-config -o jsonpath='{.metadata.uid}' \
    2>/dev/null || true
}
before="$(config_uid)"
"$ROOT/environment/create-secrets.sh"
keys_changed=no
[ "$before" = "$(config_uid)" ] || keys_changed=yes

log "SeaweedFS in namespace $STORAGE_NAMESPACE"
render "$ROOT/environment/seaweedfs/seaweedfs.yaml" | kubectl -n "$STORAGE_NAMESPACE" apply -f -
# SeaweedFS reads the identity file at start. New keys need a new pod.
if [ "$keys_changed" = yes ] && [ -n "$before" ]; then
  kubectl -n "$STORAGE_NAMESPACE" rollout restart deploy/seaweedfs
fi
kubectl -n "$STORAGE_NAMESPACE" rollout status deploy/seaweedfs --timeout=5m

log "Bucket job-artifacts"
kubectl -n "$STORAGE_NAMESPACE" delete job create-bucket --ignore-not-found
render "$ROOT/environment/seaweedfs/bucket-job.yaml" | kubectl -n "$STORAGE_NAMESPACE" apply -f -
kubectl -n "$STORAGE_NAMESPACE" wait --for=condition=complete job/create-bucket --timeout=5m

# The API reads its S3 keys at start. New keys need new pods.
if [ "$keys_changed" = yes ] && kubectl -n "$NAMESPACE" get deploy/job-api >/dev/null 2>&1; then
  log "Restarting job-api for the new S3 keys"
  kubectl -n "$NAMESPACE" rollout restart deploy/job-api
fi
