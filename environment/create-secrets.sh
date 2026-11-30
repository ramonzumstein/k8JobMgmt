#!/usr/bin/env bash
# Generates S3 identities and Grafana admin credentials. Idempotent: existing Secrets are kept,
# so re-running never rotates credentials or leaves the Secrets inconsistent.
#
# Identities (D7):
#   admin   Secret s3-admin-credentials in the storage namespace. Only the bucket Job uses it,
#           and test scripts to clean up.
#   jobapi  Secret s3-credentials in the namespace of the API. Write only, on job-artifacts.
#   reader  Secret s3-reader-credentials in the storage namespace. Read and list on
#           job-artifacts, for the checks of the test scripts.
# The identity file seaweedfs-s3-config and the admin and reader keys never enter the
# namespace of the Jobs.
source "$(dirname "$0")/lib.sh"

work="$(mktemp -d)"
chmod 700 "$work"
trap 'rm -rf "$work"' EXIT

# All four Secrets or none: a half-finished earlier run is repaired by making a new set.
have_all() {
  kubectl -n "$STORAGE_NAMESPACE" get secret seaweedfs-s3-config s3-admin-credentials \
    s3-reader-credentials >/dev/null 2>&1 &&
    kubectl -n "$NAMESPACE" get secret s3-credentials >/dev/null 2>&1
}
if have_all; then
  echo "S3 secrets already exist, keeping them"
else
  admin_ak="admin-$(openssl rand -hex 4)"; admin_sk="$(openssl rand -hex 24)"
  app_ak="jobapi-$(openssl rand -hex 4)";  app_sk="$(openssl rand -hex 24)"
  read_ak="reader-$(openssl rand -hex 4)"; read_sk="$(openssl rand -hex 24)"

  cat > "$work/s3.json" <<EOF
{
  "identities": [
    {"name": "admin",  "credentials": [{"accessKey": "$admin_ak", "secretKey": "$admin_sk"}],
     "actions": ["Admin", "Read", "Write", "List", "Tagging"]},
    {"name": "jobapi", "credentials": [{"accessKey": "$app_ak", "secretKey": "$app_sk"}],
     "actions": ["Write:job-artifacts"]},
    {"name": "reader", "credentials": [{"accessKey": "$read_ak", "secretKey": "$read_sk"}],
     "actions": ["Read:job-artifacts", "List:job-artifacts"]}
  ]
}
EOF
  printf '%s' "$admin_ak" > "$work/admin-ak"; printf '%s' "$admin_sk" > "$work/admin-sk"
  printf '%s' "$app_ak"   > "$work/app-ak";   printf '%s' "$app_sk"   > "$work/app-sk"
  printf '%s' "$read_ak"  > "$work/read-ak";  printf '%s' "$read_sk"  > "$work/read-sk"

  kubectl -n "$STORAGE_NAMESPACE" delete secret seaweedfs-s3-config s3-admin-credentials \
    s3-reader-credentials --ignore-not-found
  kubectl -n "$NAMESPACE" delete secret s3-credentials --ignore-not-found
  kubectl -n "$STORAGE_NAMESPACE" create secret generic s3-admin-credentials \
    --from-file=accessKey="$work/admin-ak" --from-file=secretKey="$work/admin-sk"
  kubectl -n "$STORAGE_NAMESPACE" create secret generic s3-reader-credentials \
    --from-file=accessKey="$work/read-ak" --from-file=secretKey="$work/read-sk"
  kubectl -n "$NAMESPACE" create secret generic s3-credentials \
    --from-file=accessKey="$work/app-ak" --from-file=secretKey="$work/app-sk"
  # The identity file last: its presence means the set is complete.
  kubectl -n "$STORAGE_NAMESPACE" create secret generic seaweedfs-s3-config \
    --from-file=s3.json="$work/s3.json"
  echo "new S3 identities created"
fi

if kubectl -n monitoring get secret grafana-admin >/dev/null 2>&1; then
  echo "grafana-admin already exists, keeping it"
else
  printf 'admin' > "$work/gf-user"
  openssl rand -hex 16 | tr -d '\n' > "$work/gf-pass"
  kubectl -n monitoring create secret generic grafana-admin \
    --from-file=admin-user="$work/gf-user" --from-file=admin-password="$work/gf-pass"
fi
