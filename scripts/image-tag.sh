#!/usr/bin/env bash
# Print the image tag for the current application code.
# Tag = "dev-" plus the first 12 characters of a hash over every file in application/ (caches excluded).
# The tag changes when code, Dockerfile or dependencies change. Otherwise it stays the same.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/application"

hash="$(find . -type f \
    ! -path '*/__pycache__/*' ! -path '*/.pytest_cache/*' ! -path '*/.ruff_cache/*' \
    ! -path '*.egg-info/*' ! -name '*.pyc' -print0 |
  LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -c1-12)"
echo "dev-$hash"
