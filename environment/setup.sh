#!/usr/bin/env bash
source "$(dirname "$0")/lib.sh"
for step in "$ROOT"/environment/steps/*.sh; do
  "$step"
done
log "Environment ready. Run: make verify-env"
