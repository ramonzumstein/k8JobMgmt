#!/usr/bin/env bash
# Shared settings and helpers. Sourced by the scripts in environment/.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=environment/versions.env
source "$ROOT/environment/versions.env"

CLUSTER_NAME="${CLUSTER_NAME:-jobplatform}"
NAMESPACE="${NAMESPACE:-jobs}"
GRAFANA="${GRAFANA:-true}"
# SeaweedFS and the S3 Secrets it needs live apart from the API and the Jobs (D6).
STORAGE_NAMESPACE="${STORAGE_NAMESPACE:-storage}"
# ServiceAccounts of the users of the platform (D23).
USERS_NAMESPACE="${USERS_NAMESPACE:-jobplatform-users}"
DEMO_USER="${DEMO_USER:-demo}"
export CLUSTER_NAME NAMESPACE GRAFANA STORAGE_NAMESPACE USERS_NAMESPACE DEMO_USER

# Local settings (D21). A value set in the shell wins, also an empty one.
if [ -z "${REGISTRY_MIRROR+x}" ] && [ -f "$ROOT/environment/local.env" ]; then
  # shellcheck source=/dev/null
  source "$ROOT/environment/local.env"
fi
REGISTRY_MIRROR="${REGISTRY_MIRROR:-}"
export REGISTRY_MIRROR

# mirror_ref <docker hub ref>: image name for the host Docker daemon.
# Kind nodes do not use it. They get containerd mirrors instead.
mirror_ref() {
  if [ -n "$REGISTRY_MIRROR" ]; then echo "$REGISTRY_MIRROR/$1"; else echo "$1"; fi
}

log() { printf '\n==> %s\n' "$*"; }

need() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "missing prerequisite: $1 (see docs/prerequisites.md)" >&2
    exit 1
  }
}

# render <file>: print the file with __TOKEN__ placeholders replaced.
render() {
  sed -e "s#__KIND_NODE_IMAGE__#$(mirror_ref "$KIND_NODE_IMAGE")#g" \
      -e "s#__CLUSTER_NAME__#${CLUSTER_NAME}#g" \
      -e "s#__SEAWEEDFS_IMAGE__#${SEAWEEDFS_IMAGE}#g" \
      -e "s#__AWSCLI_IMAGE__#${AWSCLI_IMAGE}#g" "$1"
}

# s3_run <namespace> <secret> <aws args...>: run the AWS CLI in a short-lived pod as the
# identity in the Secret (keys accessKey and secretKey). Prints the command output.
# The pod meets Pod Security "restricted", so it also runs in the namespace of the Jobs.
# The container name must equal the pod name, otherwise --overrides adds a second container.
s3_run() {
  local namespace="$1" secret="$2"
  shift 2
  local endpoint="${S3_ENDPOINT:-http://seaweedfs.${STORAGE_NAMESPACE}.svc.cluster.local:8333}"
  local pod="s3-$RANDOM$RANDOM" overrides
  # JSON built by Python, so arguments with quotes or backslashes cannot break it.
  overrides="$(python3 - "$pod" "$AWSCLI_IMAGE" "$endpoint" "$secret" "$@" <<'PY'
import json, sys
pod, image, endpoint, secret, *args = sys.argv[1:]
key = lambda k: {"valueFrom": {"secretKeyRef": {"name": secret, "key": k}}}
print(json.dumps({"spec": {
    "securityContext": {"runAsNonRoot": True, "runAsUser": 1000, "runAsGroup": 1000,
                        "seccompProfile": {"type": "RuntimeDefault"}},
    "automountServiceAccountToken": False,
    "containers": [{
        "name": pod, "image": image,
        "command": ["aws", "--endpoint-url", endpoint, *args],
        "securityContext": {"allowPrivilegeEscalation": False,
                            "capabilities": {"drop": ["ALL"]}},
        "env": [{"name": "HOME", "value": "/tmp"},
                {"name": "AWS_DEFAULT_REGION", "value": "us-east-1"},
                {"name": "AWS_ACCESS_KEY_ID", **key("accessKey")},
                {"name": "AWS_SECRET_ACCESS_KEY", **key("secretKey")}],
    }],
}}))
PY
)"
  kubectl -n "$namespace" run "$pod" --rm -i --restart=Never --quiet --pod-running-timeout=5m \
    --image="$AWSCLI_IMAGE" --overrides="$overrides"
}
