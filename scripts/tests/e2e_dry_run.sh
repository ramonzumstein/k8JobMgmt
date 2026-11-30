#!/usr/bin/env bash
# Run scripts/e2e.sh against the real API code with in-memory fakes. No cluster.
# Checks that the assertions in e2e.sh match the API answers.
# Does not cover Ingress, SeaweedFS or the Kubernetes API. Only `make e2e` covers them.
# Needs the venv from `make app-install`. Set PYTHON to use another interpreter.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# The venv of `make app-install`: VENV (absolute, or relative to the repository) or .venv.
venv="${VENV:-.venv}"
case "$venv" in /*) ;; *) venv="$ROOT/$venv" ;; esac
PYTHON="${PYTHON:-$venv/bin/python}"
PORT="${PORT:-18082}"
work="$(mktemp -d)"
api_pid=""
cleanup() {
  if [ -n "$api_pid" ]; then
    kill "$api_pid" 2>/dev/null || true
    wait "$api_pid" 2>/dev/null || true # port is free after this returns
  fi
  rm -rf "$work"
}
trap cleanup EXIT

if curl -sf "http://127.0.0.1:$PORT/health" > /dev/null; then
  echo "port $PORT is already in use, set PORT to another value"
  exit 1
fi
mkdir "$work/s3"
"$PYTHON" "$ROOT/scripts/tests/fake_api.py" "$PORT" "$work/s3" > "$work/api.log" 2>&1 &
api_pid=$!
for _ in $(seq 1 50); do
  curl -sf "http://127.0.0.1:$PORT/health" > /dev/null && break
  sleep 0.2
done
curl -sf "http://127.0.0.1:$PORT/health" > /dev/null || { cat "$work/api.log"; exit 1; }

export PATH="$ROOT/scripts/tests/fake_bin:$PATH"
export FAKE_S3_DIR="$work/s3" E2E_PORT="$PORT" E2E_OVERSIZE_STATUS=413
export E2E_POLL_SECONDS=1 E2E_TIMEOUT=30 E2E_KJOB= E2E_CHECK_ROUTES=0
export E2E_OWNER="system:serviceaccount:jobplatform-users:tester"

echo "== Run 1: the API behaves, e2e.sh must pass"
"$ROOT/scripts/e2e.sh" | tee "$work/run1.out"
if grep -q '^FAIL' "$work/run1.out"; then echo "unexpected FAIL in run 1"; exit 1; fi

echo
echo "== Cleanup: no job and no artifact is left behind"
left_jobs="$(curl -s -H "Authorization: Bearer test-token" "http://127.0.0.1:$PORT/jobs")"
left_files="$(find "$work/s3" -type f | wc -l)"
echo "jobs: $left_jobs, artifact files: $left_files"
if [ "$left_jobs" != '{"items":[]}' ] || [ "$left_files" -ne 0 ]; then
  echo "leftovers found"
  exit 1
fi

echo
echo "== Run 2: a wrong expected owner must fail exactly one check"
rc=0
E2E_OWNER=someone-else "$ROOT/scripts/e2e.sh" > "$work/run2.out" || rc=$?
grep -E '^FAIL|e2e check' "$work/run2.out"
if [ "$rc" -ne 1 ] || [ "$(grep -c '^FAIL' "$work/run2.out")" -ne 1 ]; then
  echo "expected exit code 1 and exactly one FAIL line, got exit code $rc"
  exit 1
fi

echo
echo "== Run 3: nothing listens on the port, e2e.sh must fail and still clean up"
rc=0
E2E_PORT=9 E2E_TIMEOUT=2 "$ROOT/scripts/e2e.sh" > "$work/run3.out" 2>&1 || rc=$?
grep -E 'e2e check' "$work/run3.out"
if [ "$rc" -eq 0 ] || ! grep -q '^==> Cleaning up' "$work/run3.out"; then
  echo "expected a non-zero exit code and the cleanup step, got exit code $rc"
  exit 1
fi

echo
echo "Dry run passed."
