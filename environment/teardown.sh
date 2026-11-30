#!/usr/bin/env bash
source "$(dirname "$0")/lib.sh"
need kind
log "Deleting Kind cluster '$CLUSTER_NAME'"
kind delete cluster --name "$CLUSTER_NAME"
