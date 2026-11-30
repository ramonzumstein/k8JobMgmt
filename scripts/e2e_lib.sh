#!/usr/bin/env bash
# Helpers for scripts/e2e.sh. Sourced, runs nothing.
# Each check prints PASS or FAIL and counts failures in E2E_FAILURES.
# Same style as environment/verify.sh.

E2E_HOST="${E2E_HOST:-jobs.localtest.me}"
E2E_ADDR="${E2E_ADDR:-127.0.0.1}"
E2E_PORT="${E2E_PORT:-80}"
E2E_FAILURES=0

# json_field <json> <path>: print the value at a dotted path, for example "error.code" or "items.0.name".
# Strings print as is. Other values print as JSON (null prints "null").
# Exit 1 on invalid JSON or a missing path.
json_field() {
  python3 -c '
import json, sys
try:
    node = json.loads(sys.argv[1])
    for part in sys.argv[2].split("."):
        node = node[int(part)] if isinstance(node, list) else node[part]
except (ValueError, KeyError, IndexError, TypeError):
    sys.exit(1)
print(node if isinstance(node, str) else json.dumps(node))
' "$1" "$2"
}

# json_item_names <json>: print each name in "items", one per line.
json_item_names() {
  python3 -c '
import json, sys
try:
    for item in json.loads(sys.argv[1])["items"]:
        print(item["name"])
except (ValueError, KeyError, TypeError):
    sys.exit(1)
' "$1"
}

# wait_for <timeout_seconds> <interval_seconds> <command...>: retry until the command succeeds.
# Return 1 on timeout.
wait_for() {
  local timeout="$1" interval="$2"
  shift 2
  local deadline=$((SECONDS + timeout))
  while ! "$@"; do
    if ((SECONDS >= deadline)); then
      return 1
    fi
    sleep "$interval"
  done
}

# api <METHOD> <path> [json-body] [header]: call the API through the Ingress address.
# Sets HTTP_STATUS ("000" when the connection fails), HTTP_BODY and HTTP_HEADERS (no carriage returns).
# curl --resolve maps the host name. No DNS entry needed.
# Sends "Authorization: Bearer $E2E_TOKEN" when E2E_TOKEN is set. `E2E_TOKEN= api ...` sends none.
api() {
  local method="$1" path="$2" body="${3-}" header="${4-}"
  local hdr_file body_file
  hdr_file="$(mktemp)"
  body_file="$(mktemp)"
  local args=(-sS --max-time 20 --resolve "$E2E_HOST:$E2E_PORT:$E2E_ADDR"
    -X "$method" -D "$hdr_file" -o "$body_file" -w '%{http_code}')
  if [ -n "$body" ]; then
    args+=(-H 'Content-Type: application/json' --data-binary "$body")
  fi
  if [ -n "$header" ]; then
    args+=(-H "$header")
  fi
  if [ -n "${E2E_TOKEN:-}" ]; then
    args+=(-H "Authorization: Bearer $E2E_TOKEN")
  fi
  # curl prints 000 without a response. If curl fails after a response, keep that status.
  HTTP_STATUS="$(curl "${args[@]}" "http://$E2E_HOST:$E2E_PORT$path" || true)"
  HTTP_STATUS="${HTTP_STATUS:-000}"
  HTTP_HEADERS="$(tr -d '\r' < "$hdr_file")"
  HTTP_BODY="$(cat "$body_file")"
  rm -f "$hdr_file" "$body_file"
}

# header_value <name>: print a header value of the last api call (case-insensitive).
header_value() {
  printf '%s\n' "$HTTP_HEADERS" | awk -v name="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')" '
    index($0, ":") && tolower(substr($0, 1, index($0, ":") - 1)) == name {
      sub(/^[^:]*:[ \t]*/, "")
      print
      exit
    }'
}

pass() { printf 'PASS  %s\n' "$1"; }
fail() {
  printf 'FAIL  %s\n' "$1"
  E2E_FAILURES=$((E2E_FAILURES + 1))
}

# expect_status <code> <label>: compare the status of the last api call.
expect_status() {
  if [ "$HTTP_STATUS" = "$1" ]; then
    pass "$2"
  else
    fail "$2 (HTTP $HTTP_STATUS, want $1): ${HTTP_BODY:0:200}"
  fi
}

# expect_equal <label> <want> <got>
expect_equal() {
  if [ "$2" = "$3" ]; then
    pass "$1"
  else
    fail "$1 (got [$3], want [$2])"
  fi
}

# expect_contains <label> <needle> <haystack>
expect_contains() {
  if [[ "$3" == *"$2"* ]]; then
    pass "$1"
  else
    fail "$1 (missing [$2])"
  fi
}

# check <label> <command...>: pass when the command succeeds.
check() {
  local label="$1"
  shift
  if "$@" >/dev/null 2>&1; then
    pass "$label"
  else
    fail "$label"
  fi
}

# s3_run comes from environment/lib.sh, which every caller sources first.
