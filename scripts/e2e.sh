#!/usr/bin/env bash
# End-to-end check of the deployed API. Needs the cluster (make cluster-up) and the chart
# (make build deploy). Run: `make e2e`.
#
# Creates one uniquely named job through the Ingress. Waits for it to complete.
# Reads the result artifact from S3 (AWS CLI in a pod).
# Creates a second job that runs out of memory and checks that every view reports OOMKilled.
# Checks authentication (401 without or with a bad token) and that kjob writes go through the API.
# Checks error paths, metrics and the request ID header.
# Deletes the job and artifact on exit, also after a failure.
#
# Settings (environment):
#   E2E_HOST, E2E_ADDR, E2E_PORT: where the Ingress listens (defaults jobs.localtest.me, 127.0.0.1, 80).
#   E2E_TIMEOUT: seconds to wait for job and artifact (180).
#   E2E_POLL_SECONDS: polling interval (3).
#   E2E_OVERSIZE_STATUS: expected status for a body over 16 KiB (413, from the Ingress).
#   E2E_TOKEN: token for the API. Default: a fresh token of DEMO_USER (kubectl create token).
#   E2E_OWNER: expected owner of the jobs. Default: system:serviceaccount:USERS_NAMESPACE:DEMO_USER.
#   E2E_KJOB: the kjob command (default kjob). Empty skips the kjob checks.
#   E2E_CHECK_ROUTES: 1 (default) checks that /metrics and /docs are not routed. 0 skips it.
# shellcheck disable=SC2329  # trap and wait_for call these functions
# shellcheck source=environment/lib.sh
source "$(dirname "$0")/../environment/lib.sh"
# shellcheck source=scripts/e2e_lib.sh
source "$ROOT/scripts/e2e_lib.sh"

need curl
need kubectl
need python3

E2E_TIMEOUT="${E2E_TIMEOUT:-180}"
E2E_POLL_SECONDS="${E2E_POLL_SECONDS:-3}"
E2E_OVERSIZE_STATUS="${E2E_OVERSIZE_STATUS:-413}"
S3_BUCKET="${S3_BUCKET:-job-artifacts}"

# Refuse other clusters. The script creates and deletes objects.
context="$(kubectl config current-context)"
if [ "$context" != "kind-$CLUSTER_NAME" ]; then
  echo "kubectl context is '$context', expected 'kind-$CLUSTER_NAME'" >&2
  exit 1
fi

E2E_TOKEN="${E2E_TOKEN:-$(kubectl -n "$USERS_NAMESPACE" create token "$DEMO_USER" \
  --audience=job-api --duration=1h)}"
E2E_OWNER="${E2E_OWNER:-system:serviceaccount:$USERS_NAMESPACE:$DEMO_USER}"
export E2E_TOKEN

JOB_NAME="e2e-$(date +%s)-$RANDOM"
JOB_COMMAND="echo hello-$RANDOM && sleep 3"
JOB_UID=""
ARTIFACT_KEY=""
ARTIFACT=""
# Out-of-memory job. `tail /dev/zero` keeps one endless line in memory. The Job pod has a memory
# limit, so the kernel kills it.
OOM_NAME="$JOB_NAME-oom"
OOM_COMMAND="tail /dev/zero"
OOM_UID=""
OOM_KEY=""
OOM_ARTIFACT=""
CLI_NAME="$JOB_NAME-cli"

cleanup() {
  local rc=$?
  trap - EXIT
  log "Cleaning up"
  api DELETE "/jobs/$JOB_NAME" || true
  api DELETE "/jobs/$OOM_NAME" || true
  api DELETE "/jobs/$CLI_NAME" || true
  # The API identity only writes. Cleanup uses the admin identity of the storage namespace.
  local prefix
  for prefix in "$JOB_NAME" "$OOM_NAME" "$CLI_NAME"; do
    s3_run "$STORAGE_NAMESPACE" s3-admin-credentials s3 rm "s3://$S3_BUCKET/$prefix/" \
      --recursive >/dev/null 2>&1 || true
  done
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

job_finished() {
  api GET "/jobs/$JOB_NAME"
  case "$(json_field "$HTTP_BODY" status)" in
    Completed | Failed) return 0 ;;
    *) return 1 ;;
  esac
}

oom_failed() {
  api GET "/jobs/$OOM_NAME"
  [ "$(json_field "$HTTP_BODY" status)" = "Failed" ]
}

# oom_pod_field <jsonpath after containerStatuses[0].state.terminated>
oom_pod_field() {
  kubectl -n "$NAMESPACE" get pods -l "job-name=$OOM_NAME" \
    -o "jsonpath={.items[0].status.containerStatuses[0].state.terminated.$1}"
}

fetch_oom_artifact() {
  OOM_ARTIFACT="$(s3_run "$STORAGE_NAMESPACE" s3-reader-credentials s3 cp "s3://$S3_BUCKET/$OOM_KEY" - 2>/dev/null)" &&
    [ -n "$OOM_ARTIFACT" ]
}

job_gone() {
  api GET "/jobs/$JOB_NAME"
  [ "$HTTP_STATUS" = "404" ]
}

fetch_artifact() {
  ARTIFACT="$(s3_run "$STORAGE_NAMESPACE" s3-reader-credentials s3 cp "s3://$S3_BUCKET/$ARTIFACT_KEY" - 2>/dev/null)" &&
    [ -n "$ARTIFACT" ]
}

log "Deployment and Ingress"
check "deployment job-api is rolled out" \
  kubectl -n "$NAMESPACE" rollout status deployment/job-api --timeout=120s
api GET /health
expect_status 200 "GET /health through the Ingress"
expect_equal "health body" "ok" "$(json_field "$HTTP_BODY" status)"
api GET /health "" "X-Request-ID: e2e-req-$JOB_NAME"
expect_equal "X-Request-ID is echoed" "e2e-req-$JOB_NAME" "$(header_value X-Request-ID)"
api GET /health
check "X-Request-ID is generated when the client sends none" test -n "$(header_value X-Request-ID)"

log "Authentication and routing"
E2E_TOKEN= api POST /jobs "{\"name\":\"$JOB_NAME\",\"command\":\"true\"}"
expect_status 401 "POST /jobs without a token returns 401"
expect_equal "401 error code" "unauthenticated" "$(json_field "$HTTP_BODY" error.code || true)"
expect_contains "401 has a Bearer challenge" "Bearer" "$(header_value WWW-Authenticate)"
E2E_TOKEN=not-a-token api GET /jobs
expect_status 401 "GET /jobs with a bad token returns 401"
if [ "${E2E_CHECK_ROUTES:-1}" = 1 ]; then  # the dry run has no Ingress
  api GET /metrics
  expect_status 404 "/metrics is not routed through the Ingress"
  api GET /docs
  expect_status 404 "/docs is not routed through the Ingress"
fi

log "Create job $JOB_NAME"
body="{\"name\":\"$JOB_NAME\",\"command\":\"$JOB_COMMAND\"}"
api POST /jobs "$body"
expect_status 201 "POST /jobs creates the job"
expect_equal "Location header" "/jobs/$JOB_NAME" "$(header_value Location)"
expect_equal "job name in the response" "$JOB_NAME" "$(json_field "$HTTP_BODY" name)"
JOB_UID="$(json_field "$HTTP_BODY" uid || true)"
expect_equal "the caller is the owner" "$E2E_OWNER" "$(json_field "$HTTP_BODY" owner || true)"
check "job uid is set" test -n "$JOB_UID"
if [ -n "$JOB_UID" ]; then
  ARTIFACT_KEY="$JOB_NAME/$JOB_UID/result.json"
fi

log "Idempotency and errors"
api POST /jobs "$body"
expect_status 200 "retry with the same command returns 200"
expect_equal "retry returns the same job" "$JOB_UID" "$(json_field "$HTTP_BODY" uid || true)"
api POST /jobs "{\"name\":\"$JOB_NAME\",\"command\":\"echo different\"}"
expect_status 409 "same name with another command returns 409"
expect_equal "conflict error code" "conflict" "$(json_field "$HTTP_BODY" error.code || true)"
api POST /jobs '{"name":"Not_A_Valid_Name","command":"true"}'
expect_status 400 "invalid name returns 400"
expect_equal "invalid error code" "invalid_request" "$(json_field "$HTTP_BODY" error.code || true)"
big_command="$(head -c 20000 /dev/zero | tr '\0' 'a')"
api POST /jobs "{\"name\":\"$JOB_NAME-big\",\"command\":\"$big_command\"}"
expect_status "$E2E_OVERSIZE_STATUS" "a body over 16 KiB is rejected"
api GET /jobs
expect_status 200 "GET /jobs"
names="$(json_item_names "$HTTP_BODY" || true)"
check "GET /jobs lists the new job" grep -qxF "$JOB_NAME" <<<"$names"
api GET "/jobs/$JOB_NAME"
expect_status 200 "GET /jobs/<name>"
expect_equal "command is stored" "$JOB_COMMAND" "$(json_field "$HTTP_BODY" command || true)"
api GET /jobs/does-not-exist
expect_status 404 "GET unknown job returns 404"
expect_equal "not_found error code" "not_found" "$(json_field "$HTTP_BODY" error.code || true)"

log "Wait for completion (up to ${E2E_TIMEOUT}s)"
if wait_for "$E2E_TIMEOUT" "$E2E_POLL_SECONDS" job_finished; then
  expect_equal "job status" "Completed" "$(json_field "$HTTP_BODY" status || true)"
  check "completionTime is set" test "$(json_field "$HTTP_BODY" completionTime || echo null)" != "null"
else
  fail "job did not finish within ${E2E_TIMEOUT}s"
fi

log "Artifact in S3"
if [ -n "$ARTIFACT_KEY" ] && wait_for "$E2E_TIMEOUT" "$E2E_POLL_SECONDS" fetch_artifact; then
  pass "artifact s3://$S3_BUCKET/$ARTIFACT_KEY exists"
  expect_equal "artifact name" "$JOB_NAME" "$(json_field "$ARTIFACT" name || true)"
  expect_equal "artifact uid" "$JOB_UID" "$(json_field "$ARTIFACT" uid || true)"
  expect_equal "artifact status" "Completed" "$(json_field "$ARTIFACT" status || true)"
  expect_equal "artifact command" "$JOB_COMMAND" "$(json_field "$ARTIFACT" command || true)"
else
  fail "artifact s3://$S3_BUCKET/${ARTIFACT_KEY:-<unknown>} was not found"
fi

log "Delete"
api DELETE "/jobs/$JOB_NAME"
expect_status 204 "DELETE /jobs/<name> returns 204"
check "the job is gone" wait_for 60 2 job_gone
if [ -n "$ARTIFACT_KEY" ]; then
  check "the artifact stays after the job is deleted" fetch_artifact
fi

log "Out-of-memory job $OOM_NAME"
api POST /jobs "{\"name\":\"$OOM_NAME\",\"command\":\"$OOM_COMMAND\"}"
expect_status 201 "POST /jobs creates the memory-hungry job"
OOM_UID="$(json_field "$HTTP_BODY" uid || true)"
if [ -n "$OOM_UID" ]; then
  OOM_KEY="$OOM_NAME/$OOM_UID/result.json"
fi
check "API reports the memory-hungry job as Failed" \
  wait_for "$E2E_TIMEOUT" "$E2E_POLL_SECONDS" oom_failed
expect_equal "pod terminated reason" "OOMKilled" "$(oom_pod_field reason || true)"
expect_equal "pod exit code" "137" "$(oom_pod_field exitCode || true)"
# E2E_KJOB is the kjob command. Empty skips the check. The dry run has no cluster for it.
if [ -n "${E2E_KJOB-kjob}" ] && command -v "${E2E_KJOB:-kjob}" >/dev/null 2>&1; then
  inspect="$("${E2E_KJOB:-kjob}" -n "$NAMESPACE" inspect "$OOM_NAME" 2>&1 || true)"
  expect_contains "kjob inspect shows Status: Failed" "Status: Failed" "$inspect"
  expect_contains "kjob inspect shows Reason: OOMKilled" "Reason: OOMKilled" "$inspect"
  expect_contains "kjob inspect shows Exit code: 137" "Exit code: 137" "$inspect"
else
  echo "SKIP  kjob is not available, inspect checks skipped"
fi
if [ -n "$OOM_KEY" ] && wait_for "$E2E_TIMEOUT" "$E2E_POLL_SECONDS" fetch_oom_artifact; then
  pass "artifact s3://$S3_BUCKET/$OOM_KEY exists"
  expect_equal "artifact status of the memory-hungry job" "Failed" \
    "$(json_field "$OOM_ARTIFACT" status || true)"
else
  fail "artifact s3://$S3_BUCKET/${OOM_KEY:-<unknown>} was not found"
fi

log "kjob writes through the API"
# kjob reaches the API by name. Skip when jobs.localtest.me does not resolve here.
if [ -n "${E2E_KJOB-kjob}" ] && command -v "${E2E_KJOB:-kjob}" >/dev/null 2>&1 &&
  getent hosts "$E2E_HOST" >/dev/null 2>&1; then
  export KJOB_SERVER="http://$E2E_HOST:$E2E_PORT" KJOB_TOKEN="$E2E_TOKEN"
  out="$("${E2E_KJOB:-kjob}" -n "$NAMESPACE" create "$CLI_NAME" -c true 2>&1 || true)"
  expect_equal "kjob create" "Job $CLI_NAME created" "$out"
  api GET "/jobs/$CLI_NAME"
  expect_equal "a kjob job has the API's owner" "$E2E_OWNER" "$(json_field "$HTTP_BODY" owner || true)"
  out="$(KJOB_TOKEN=not-a-token "${E2E_KJOB:-kjob}" create "$CLI_NAME-x" -c true 2>&1 || true)"
  expect_contains "kjob without a valid token fails" "authentication failed" "$out"
  out="$("${E2E_KJOB:-kjob}" -n "$NAMESPACE" delete "$CLI_NAME" 2>&1 || true)"
  expect_equal "kjob delete" "Job $CLI_NAME deleted" "$out"
else
  echo "SKIP  kjob or DNS for $E2E_HOST not available, kjob write checks skipped"
fi

log "Metrics"
# Not routed through the Ingress. Read it through the API server's service proxy.
metrics="$(kubectl get --raw "/api/v1/namespaces/$NAMESPACE/services/job-api:http/proxy/metrics" \
  2>/dev/null || true)"
expect_contains "metrics has jobs_submitted_total" "jobs_submitted_total" "$metrics"
expect_contains "metrics has http_request_duration_seconds" "http_request_duration_seconds" "$metrics"
expect_contains "metrics has auth_failures_total" 'auth_failures_total{reason="missing"}' "$metrics"

echo
if [ "$E2E_FAILURES" -eq 0 ]; then
  echo "All e2e checks passed."
else
  echo "$E2E_FAILURES e2e check(s) failed."
fi
exit "$E2E_FAILURES"
