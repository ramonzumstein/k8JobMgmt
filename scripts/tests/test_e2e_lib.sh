#!/usr/bin/env bash
# Unit tests for scripts/e2e_lib.sh. No cluster needed.
# Stubs replace curl and kubectl. They record arguments and return canned answers.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
mkdir "$WORK/bin"
export STUB_DIR="$WORK"

cat > "$WORK/bin/curl" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$@" > "$STUB_DIR/curl.args"
out="" hdr=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift ;;
    -D) hdr="$2"; shift ;;
  esac
  shift
done
[ -z "${STUB_FAIL:-}" ] || exit 7
[ -z "$out" ] || printf '%s' "${STUB_BODY:-}" > "$out"
[ -z "$hdr" ] || printf '%b' "${STUB_HEADERS:-}" > "$hdr"
printf '%s' "${STUB_STATUS:-200}"
STUB
cat > "$WORK/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
: > "$STUB_DIR/kubectl.args"
for arg in "$@"; do
  case "$arg" in
    --overrides=*) printf '%s' "${arg#--overrides=}" > "$STUB_DIR/overrides.json" ;;
    *) printf '%s\n' "$arg" >> "$STUB_DIR/kubectl.args" ;;
  esac
done
echo "stub-output"
STUB
chmod +x "$WORK/bin/curl" "$WORK/bin/kubectl"
export PATH="$WORK/bin:$PATH"

# shellcheck source=environment/lib.sh
source "$HERE/../../environment/lib.sh"  # s3_run lives here
set +e
NAMESPACE="jobs"
AWSCLI_IMAGE="amazon/aws-cli:test"
unset S3_ENDPOINT
# shellcheck source=scripts/e2e_lib.sh
source "$HERE/../e2e_lib.sh"

failures=0
assert_eq() { # name want got
  if [ "$2" = "$3" ]; then
    echo "PASS  $1"
  else
    echo "FAIL  $1: want [$2] got [$3]"
    failures=$((failures + 1))
  fi
}
assert_rc() { # name want-rc command...
  local name="$1" want="$2" rc=0
  shift 2
  "$@" >/dev/null 2>&1 || rc=$?
  assert_eq "$name" "$want" "$rc"
}

# --- json_field
json='{"name":"a","n":3,"gone":null,"ok":true,"error":{"code":"conflict"},"items":[{"name":"x"},{"name":"y"}]}'
assert_eq "json_field string" "a" "$(json_field "$json" name)"
assert_eq "json_field number" "3" "$(json_field "$json" n)"
assert_eq "json_field null" "null" "$(json_field "$json" gone)"
assert_eq "json_field bool" "true" "$(json_field "$json" ok)"
assert_eq "json_field nested" "conflict" "$(json_field "$json" error.code)"
assert_eq "json_field list index" "y" "$(json_field "$json" items.1.name)"
assert_rc "json_field missing key" 1 json_field "$json" nope
assert_rc "json_field bad index" 1 json_field "$json" items.5.name
assert_rc "json_field invalid json" 1 json_field "not json" name
assert_eq "json_item_names" "x
y" "$(json_item_names "$json")"
assert_rc "json_item_names without items" 1 json_item_names '{"a":1}'

# --- wait_for
echo 0 > "$WORK/count"
# shellcheck disable=SC2329  # wait_for calls it
third_time() {
  local n
  n=$(( $(cat "$WORK/count") + 1 ))
  echo "$n" > "$WORK/count"
  [ "$n" -ge 3 ]
}
assert_rc "wait_for returns 0 once the command succeeds" 0 wait_for 5 0.1 third_time
assert_eq "wait_for polled until the third attempt" "3" "$(cat "$WORK/count")"
start=$SECONDS
assert_rc "wait_for returns 1 on timeout" 1 wait_for 1 0.2 false
elapsed=$((SECONDS - start))
assert_eq "wait_for gave up after about one second" "yes" "$([ "$elapsed" -ge 1 ] && [ "$elapsed" -le 3 ] && echo yes || echo "no ($elapsed s)")"
start=$SECONDS
assert_rc "wait_for with a true command returns at once" 0 wait_for 30 5 true
assert_eq "wait_for did not sleep" "0" "$((SECONDS - start))"

# --- api
export STUB_STATUS=201 STUB_BODY='{"name":"j1"}'
export STUB_HEADERS='HTTP/1.1 201 Created\r\nLocation: /jobs/j1\r\nX-Request-ID: abc\r\n'
# shellcheck disable=SC2329  # assert_rc calls it
sent() { grep -qxF -- "$1" "$WORK/curl.args"; }  # true when curl got exactly this argument
api POST /jobs '{"name":"j1","command":"true"}' 'X-Request-ID: from-client'
assert_eq "api sets HTTP_STATUS" "201" "$HTTP_STATUS"
assert_eq "api sets HTTP_BODY" '{"name":"j1"}' "$HTTP_BODY"
assert_eq "header_value finds a header" "/jobs/j1" "$(header_value location)"
assert_eq "header_value ignores case and strips CR" "abc" "$(header_value X-REQUEST-id)"
assert_eq "header_value of a missing header is empty" "" "$(header_value etag)"
assert_rc "curl resolves the host without DNS" 0 sent "jobs.localtest.me:80:127.0.0.1"
assert_rc "curl gets the --resolve flag" 0 sent "--resolve"
assert_rc "curl uses the method" 0 sent "POST"
assert_rc "curl uses the URL with host and port" 0 sent "http://jobs.localtest.me:80/jobs"
assert_rc "curl sends the JSON body" 0 sent '{"name":"j1","command":"true"}'
assert_rc "curl sends the content type" 0 sent "Content-Type: application/json"
assert_rc "curl sends the extra header" 0 sent "X-Request-ID: from-client"

api GET /health
assert_rc "a GET sends no body" 1 sent "--data-binary"
assert_rc "a GET sends no content type" 1 sent "Content-Type: application/json"

E2E_HOST=api.test E2E_ADDR=10.1.2.3 E2E_PORT=8080 api GET /x
assert_rc "the resolve entry can be overridden" 0 sent "api.test:8080:10.1.2.3"
assert_rc "the URL can be overridden" 0 sent "http://api.test:8080/x"

STUB_FAIL=1 api GET /health
assert_eq "a connection failure gives status 000" "000" "$HTTP_STATUS"

# --- expect_* and check
E2E_FAILURES=0
HTTP_STATUS=200 HTTP_BODY='{"error":"x"}'
expect_status 200 "status ok" > "$WORK/out"
assert_eq "expect_status passes" "PASS  status ok" "$(cat "$WORK/out")"
expect_status 201 "status wrong" > "$WORK/out"
assert_eq "expect_status fails with both codes" "FAIL  status wrong (HTTP 200, want 201): {\"error\":\"x\"}" "$(cat "$WORK/out")"
expect_equal "equal ok" a a > "$WORK/out"
expect_equal "equal bad" a b >> "$WORK/out"
assert_eq "expect_equal" "PASS  equal ok
FAIL  equal bad (got [b], want [a])" "$(cat "$WORK/out")"
expect_contains "contains ok" "metric_a" "# TYPE metric_a counter" > "$WORK/out"
expect_contains "contains bad" "metric_b" "# TYPE metric_a counter" >> "$WORK/out"
assert_eq "expect_contains" "PASS  contains ok
FAIL  contains bad (missing [metric_b])" "$(cat "$WORK/out")"
check "check ok" true > "$WORK/out"
check "check bad" false >> "$WORK/out"
assert_eq "check" "PASS  check ok
FAIL  check bad" "$(cat "$WORK/out")"
assert_eq "failures are counted" "4" "$E2E_FAILURES"

# --- s3_run
s3_run storage s3-reader-credentials s3 cp s3://job-artifacts/a/b/result.json - > "$WORK/out"
assert_eq "s3_run returns the command output" "stub-output" "$(cat "$WORK/out")"
overrides="$(cat "$WORK/overrides.json")"
pod="$(sed -n '4p' "$WORK/kubectl.args")"
parsed="$(python3 -c '
import json, sys
spec = json.loads(sys.argv[1])["spec"]["containers"]
assert len(spec) == 1
c = spec[0]
env = {e["name"]: e for e in c["env"]}
print(c["name"])
print(" ".join(c["command"]))
print(env["AWS_ACCESS_KEY_ID"]["valueFrom"]["secretKeyRef"]["name"])
print(c["image"])
sc = json.loads(sys.argv[1])["spec"]["securityContext"]
print(sc["runAsNonRoot"], c["securityContext"]["capabilities"]["drop"] == ["ALL"])
' "$overrides")"
assert_eq "the container name equals the pod name" "$pod" "$(sed -n 1p <<<"$parsed")"
assert_eq "the AWS command targets the S3 endpoint in the storage namespace" "aws --endpoint-url http://seaweedfs.storage.svc.cluster.local:8333 s3 cp s3://job-artifacts/a/b/result.json -" "$(sed -n 2p <<<"$parsed")"
assert_eq "the credentials come from the named Secret" "s3-reader-credentials" "$(sed -n 3p <<<"$parsed")"
assert_eq "the pod meets Pod Security restricted" "True True" "$(sed -n 5p <<<"$parsed")"
assert_eq "the pinned AWS CLI image is used" "amazon/aws-cli:test" "$(sed -n 4p <<<"$parsed")"
assert_eq "kubectl runs in the given namespace" "yes" "$(grep -qx 'storage' "$WORK/kubectl.args" && grep -qx -- '-n' "$WORK/kubectl.args" && echo yes || echo no)"

echo
if [ "$failures" -eq 0 ]; then echo "All e2e_lib tests passed."; else echo "$failures e2e_lib test(s) failed."; fi
exit "$failures"
