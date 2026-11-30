#!/usr/bin/env bash
# Checks monitoring on the live cluster: target, rules, recording rule, Grafana dashboard.
# Needs `make cluster-up` and a deployed chart.
# Sends a few GET requests, so request metrics have data.
source "$(dirname "$0")/../environment/lib.sh"
set +e
need kubectl
need curl
need python3

PROM_PORT="${PROM_PORT:-19090}"
GRAFANA_PORT="${GRAFANA_PORT:-13000}"
API_BASE="${API_BASE:-http://jobs.localtest.me}"
API_RESOLVE="${API_RESOLVE:-jobs.localtest.me:80:127.0.0.1}"
EXPECTED_TARGETS="${EXPECTED_TARGETS:-2}"
WAIT_SECONDS="${WAIT_SECONDS:-150}"
POLL_SECONDS="${POLL_SECONDS:-3}"
PROM="http://127.0.0.1:$PROM_PORT"
GRAFANA_URL="http://127.0.0.1:$GRAFANA_PORT"

failures=0
pids=()
cleanup() { for pid in "${pids[@]}"; do kill "$pid" 2>/dev/null; done; }
trap cleanup EXIT

forward() { # args: service, local port, remote port
  kubectl -n monitoring port-forward "svc/$1" "$2:$3" >/dev/null 2>&1 &
  pids+=("$!")
}

traffic() {
  local i
  for i in 1 2 3 4 5; do
    curl -s -o /dev/null --max-time 5 --resolve "$API_RESOLVE" "$API_BASE/jobs"
  done
  curl -s -o /dev/null --max-time 5 --resolve "$API_RESOLVE" "$API_BASE/jobs/no-such-job"
}

# check <name> <command...>: retry until WAIT_SECONDS pass. Send traffic between tries.
check() {
  local name="$1"
  shift
  local deadline=$((SECONDS + WAIT_SECONDS))
  until "$@" >/dev/null 2>&1; do
    if [ "$SECONDS" -ge "$deadline" ]; then
      echo "FAIL  $name"
      failures=$((failures + 1))
      return
    fi
    traffic
    sleep "$POLL_SECONDS"
  done
  echo "PASS  $name"
}

prom_query() { curl -sf --max-time 10 --get "$PROM/api/v1/query" --data-urlencode "query=$1"; }

# Print value of first series, or "none".
first_value() {
  python3 -c '
import json, sys
result = json.load(sys.stdin)["data"]["result"]
print(result[0]["value"][1] if result else "none")'
}

targets_up() {
  local count
  count="$(prom_query "count(up{job=\"job-api\",namespace=\"$NAMESPACE\"} == 1)" | first_value)"
  [ "$count" != none ] && [ "${count%.*}" -ge "$EXPECTED_TARGETS" ]
}

rules_loaded() {
  curl -sf --max-time 10 "$PROM/api/v1/rules" | python3 -c '
import json, sys
groups = json.load(sys.stdin)["data"]["groups"]
rules = {r["name"]: r for g in groups for r in g["rules"]}
need = ["JobApiDown", "JobSubmissionErrorsHigh", "JobFailureRateHigh", "JobApiLatencyHigh", "job_api:latency_sli:ratio_rate5m"]
sys.exit(0 if all(n in rules and rules[n].get("health") == "ok" for n in need) else 1)'
}

recording_rule_has_data() {
  local value
  value="$(prom_query "job_api:latency_sli:ratio_rate5m{namespace=\"$NAMESPACE\"}" | first_value)"
  [ "$value" != none ]
}

api_down_not_firing() {
  [ "$(prom_query 'count(ALERTS{alertname="JobApiDown",alertstate="firing"})' | first_value)" = none ]
}

grafana_get() { # arg: path. Password via curl -K, so ps does not show it
  curl -sf --max-time 10 -K <(printf 'user = "%s:%s"\n' "$GRAFANA_USER" "$GRAFANA_PASSWORD") \
    "$GRAFANA_URL$1"
}

dashboard_listed() {
  grafana_get "/api/search?query=Job%20API" | python3 -c '
import json, sys
sys.exit(0 if any(d.get("uid") == "job-api" for d in json.load(sys.stdin)) else 1)'
}

datasource_present() { grafana_get "/api/datasources/uid/prometheus"; }

forward kube-prometheus-stack-prometheus "$PROM_PORT" 9090
check prometheus_reachable curl -sf --max-time 5 "$PROM/-/ready"
traffic
check target_up targets_up
check rules_loaded rules_loaded
check recording_rule_has_data recording_rule_has_data
check api_down_not_firing api_down_not_firing

if [ "$GRAFANA" = "true" ]; then
  GRAFANA_USER="$(kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-user}' | base64 -d)"
  GRAFANA_PASSWORD="$(kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d)"
  forward kube-prometheus-stack-grafana "$GRAFANA_PORT" 80
  check grafana_reachable curl -sf --max-time 5 "$GRAFANA_URL/api/health"
  check grafana_datasource_uid datasource_present
  check grafana_dashboard_loaded dashboard_listed
else
  echo "SKIP  grafana checks (GRAFANA=$GRAFANA)"
fi

if [ "$failures" -gt 0 ]; then
  echo "$failures check(s) failed"
  exit 1
fi
echo "all observability checks passed"
