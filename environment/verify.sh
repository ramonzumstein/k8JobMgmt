#!/usr/bin/env bash
# Verifies the environment. Run all checks, or name specific ones.
source "$(dirname "$0")/lib.sh"
set +e

failures=0

check() {
  local name="$1"; shift
  if "$@" >/dev/null 2>&1; then
    echo "PASS  $name"
  else
    echo "FAIL  $name"
    failures=$((failures + 1))
  fi
}

nodes_ready()        { [ "$(kubectl get nodes --no-headers | grep -c ' Ready ')" -eq 3 ]; }
# KIND_NODE_IMAGE is kindest/node:vX.Y.Z@sha256:... (environment/versions.env).
node_version="${KIND_NODE_IMAGE#*:}"; node_version="${node_version%%@*}"
node_version_pinned() { kubectl get nodes -o jsonpath='{.items[*].status.nodeInfo.kubeletVersion}' | grep -q "$node_version"; }
ingress_ready()      { kubectl -n nginx-ingress wait --for=condition=Ready pod -l app.kubernetes.io/name=nginx-ingress --timeout=5s; }
ingress_responds()   { [ "$(curl -s -o /dev/null -w '%{http_code}' -H 'Host: probe.localtest.me' http://127.0.0.1/)" = "404" ]; }
secrets_exist()      { kubectl -n "$NAMESPACE" get secret s3-credentials &&
                       kubectl -n "$STORAGE_NAMESPACE" get secret seaweedfs-s3-config s3-admin-credentials s3-reader-credentials; }
# The API's S3 Secret is the only one in the namespace of the Jobs.
no_storage_secrets_in_jobs() { ! kubectl -n "$NAMESPACE" get secret seaweedfs-s3-config s3-admin-credentials 2>/dev/null | grep -q .; }
seaweedfs_ready()    { kubectl -n "$STORAGE_NAMESPACE" rollout status deploy/seaweedfs --timeout=5s; }
bucket_exists()      { s3_run "$STORAGE_NAMESPACE" s3-reader-credentials s3api head-bucket --bucket job-artifacts; }
app_can_write()      { s3_run "$NAMESPACE" s3-credentials s3api put-object --bucket job-artifacts --key verify/ping.txt --body /etc/hostname; }
# The API only writes artifacts (D7). Reading and creating buckets must fail with AccessDenied,
# not for any other reason (a pod that does not start would also "fail").
# Output first, then grep: with pipefail, a pipeline would return the (expected) aws error.
# kubectl run -i can lose the output of a pod that ends fast, so try up to three times.
denied() {
  local out try
  for try in 1 2 3; do
    out="$(s3_run "$NAMESPACE" s3-credentials s3api "$@" 2>&1)"
    grep -q AccessDenied <<<"$out" && return 0
  done
  return 1
}
app_cannot_read()    { denied get-object --bucket job-artifacts --key verify/ping.txt /tmp/out; }
app_cannot_create()  { denied create-bucket --bucket should-not-exist; }
cleanup_ping()       { s3_run "$STORAGE_NAMESPACE" s3-admin-credentials s3 rm s3://job-artifacts/verify/ping.txt; }
# Pod Security "restricted" is enforced: a privileged pod is rejected at admission.
pod_security_enforced() {
  [ "$(kubectl get ns "$NAMESPACE" -o jsonpath='{.metadata.labels.pod-security\.kubernetes\.io/enforce}')" = restricted ] &&
    ! kubectl -n "$NAMESPACE" run psa-probe --image=busybox:1.37 --restart=Never --privileged --dry-run=server -o name
}
demo_user_exists()   { kubectl -n "$USERS_NAMESPACE" get serviceaccount "$DEMO_USER"; }
prometheus_ready()   { kubectl -n monitoring rollout status statefulset/prometheus-kube-prometheus-stack-prometheus --timeout=5s; }
crds_present()       { kubectl get crd servicemonitors.monitoring.coreos.com prometheusrules.monitoring.coreos.com; }
grafana_ready()      { [ "$GRAFANA" != "true" ] || kubectl -n monitoring rollout status deploy/kube-prometheus-stack-grafana --timeout=5s; }
ports_loopback_only() { ! docker port "$CLUSTER_NAME-control-plane" | grep -E '^(80|443)/tcp' | grep -vq '127.0.0.1:'; }
registry_mirror()    { [ -z "$REGISTRY_MIRROR" ] || docker exec "$CLUSTER_NAME-control-plane" test -s /etc/containerd/certs.d/quay.io/hosts.toml; }
grafana_pw_set()     { [ "$GRAFANA" != "true" ] || kubectl -n monitoring get secret grafana-admin; }

ALL_CHECKS=(nodes_ready node_version_pinned ingress_ready ingress_responds secrets_exist
            no_storage_secrets_in_jobs seaweedfs_ready bucket_exists app_can_write app_cannot_read
            app_cannot_create cleanup_ping pod_security_enforced demo_user_exists
            prometheus_ready crds_present grafana_ready grafana_pw_set registry_mirror
            ports_loopback_only)

if [ "$#" -gt 0 ]; then checks=("$@"); else checks=("${ALL_CHECKS[@]}"); fi
for c in "${checks[@]}"; do check "$c" "$c"; done

echo
if [ "$failures" -eq 0 ]; then echo "All checks passed."; else echo "$failures check(s) failed."; fi
exit "$failures"
