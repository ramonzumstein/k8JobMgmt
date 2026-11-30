#!/usr/bin/env bash
# Breaks the rendered rules in several ways. Each break must fail `promtool test rules`.
# Prints one line per mutation. Exits 1 if any mutation passes.
source "$(dirname "$0")/../environment/lib.sh"
need helm
need promtool

OUT="$ROOT/build/observability/rules.yaml"
TESTS=("$ROOT"/tests/observability/rules/*.test.yaml)
mkdir -p "$(dirname "$OUT")"

render_rules() { # args: extra helm args
  helm template job-api "$ROOT/helm/job-api" --namespace "$NAMESPACE" "$@" \
    | python3 "$ROOT/scripts/rules_from_chart.py" - -o "$OUT"
}

# edit_rules <old> <new>: replace text in the first matching rule expression.
edit_rules() {
  OLD="$1" NEW="$2" OUT="$OUT" python3 - <<'PY'
import os
import yaml

path, old, new = os.environ["OUT"], os.environ["OLD"], os.environ["NEW"]
data = yaml.safe_load(open(path))
for group in data["groups"]:
    for rule in group["rules"]:
        if old in rule["expr"]:
            rule["expr"] = rule["expr"].replace(old, new, 1)
            open(path, "w").write(yaml.safe_dump(data, sort_keys=False, width=1000))
            raise SystemExit(0)
raise SystemExit("mutation target not found: " + old)
PY
}

missed=0
check() { # arg: description. Rules stay valid. Tests must fail on them
  promtool check rules "$OUT" >/dev/null || { echo "mutation made the rules invalid: $1" >&2; exit 1; }
  if promtool test rules "${TESTS[@]}" >/dev/null 2>&1; then
    echo "NOT DETECTED  $1"
    missed=$((missed + 1))
  else
    echo "detected      $1"
  fi
}

trap 'render_rules' EXIT # restore clean rules, also after an error

render_rules
promtool test rules "${TESTS[@]}" >/dev/null || { echo "tests fail before any mutation" >&2; exit 1; }

render_rules --set prometheusRule.failureRate.ratio=0.6
check "failure ratio raised from 0.2 to 0.6"
render_rules --set prometheusRule.failureRate.minJobs=1
check "minimum job count lowered from 5 to 1"
render_rules --set prometheusRule.apiDown.for=10m
check "JobApiDown wait raised from 2m to 10m"
render_rules --set-string prometheusRule.slo.threshold=1
check "SLO bucket changed from 0.5 to 1"

render_rules; edit_rules '
or
absent(up{job="job-api", namespace="jobs"})' ''
check "absent() branch removed from JobApiDown"
render_rules; edit_rules '
or
sum(kube_deployment_status_replicas_available{deployment="job-api", namespace="jobs"}) < 2' ''
check "available replicas branch removed from JobApiDown"
render_rules; edit_rules ', route!~"/health|/metrics"' ''
check "route exclusion removed from the latency ratio"
render_rules; edit_rules 'job_submission_errors_total' 'job_submission_rejected_total'
check "submission alert counts client rejections"

render_rules
promtool test rules "${TESTS[@]}" >/dev/null || { echo "tests fail after restoring" >&2; exit 1; }
echo "restored, all tests pass"
[ "$missed" -eq 0 ] || { echo "$missed mutation(s) not detected" >&2; exit 1; }
