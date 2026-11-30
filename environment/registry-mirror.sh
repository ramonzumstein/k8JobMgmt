#!/usr/bin/env bash
# Send image pulls of every Kind node through REGISTRY_MIRROR (D21).
# Writes one containerd hosts.toml per upstream registry. No restart needed.
# Without REGISTRY_MIRROR the nodes pull from the public registries.
source "$(dirname "$0")/lib.sh"

if [ -z "$REGISTRY_MIRROR" ]; then
  echo "REGISTRY_MIRROR is not set, nodes pull from public registries"
  exit 0
fi
for tool in docker kind python3; do need "$tool"; done

auth="$(python3 "$ROOT/environment/docker_auth.py" "$REGISTRY_MIRROR")"

# upstream|path prefix on the mirror. Checked against docker-mirror.
# quay.io needs its prefix. The bare path can hit another member repository.
# registry.k8s.io works only without a prefix.
UPSTREAMS=("docker.io|" "registry.k8s.io|" "quay.io|quay.io" "ghcr.io|ghcr.io")

hosts_toml() {
  local upstream="$1" prefix="$2" url="https://$REGISTRY_MIRROR" extra=""
  if [ -n "$prefix" ]; then
    url="$url/v2/$prefix"
    extra="  override_path = true"
  fi
  cat <<EOF
server = "https://$upstream"

[host."$url"]
  capabilities = ["pull", "resolve"]
$extra
  [host."$url".header]
    Authorization = "Basic $auth"
EOF
}

for node in $(kind get nodes --name "$CLUSTER_NAME"); do
  for entry in "${UPSTREAMS[@]}"; do
    upstream="${entry%%|*}"
    prefix="${entry#*|}"
    dir="/etc/containerd/certs.d/$upstream"
    # Credentials go through stdin. They never show in the process list.
    hosts_toml "$upstream" "$prefix" | docker exec -i "$node" sh -c \
      "umask 077 && mkdir -p '$dir' && cat > '$dir/hosts.toml'"
  done
  echo "node $node pulls through $REGISTRY_MIRROR"
done
