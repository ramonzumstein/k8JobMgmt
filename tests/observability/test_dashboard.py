import json
import re
import shutil
import subprocess

import pytest
import yaml
from helm_util import ROOT, load_script, of_kind, render

gen = load_script("gen_dashboard")
DASHBOARD = ROOT / "helm" / "job-api" / "files" / "dashboard.json"

# Contract metric names, plus series the dashboard also reads.
APP_METRICS = {
    "jobs_submitted_total",
    "jobs_completed_total",
    "jobs_failed_total",
    "job_submission_errors_total",
    "job_submission_rejected_total",
    "s3_upload_errors_total",
    "http_request_duration_seconds_bucket",
    "http_request_duration_seconds_count",
    "k8s_api_reachable",
}
OTHER_METRICS = {"up", "kube_deployment_status_replicas_available"}
# kube-state-metrics and Prometheus series for the Job execution row.
CLUSTER_METRICS = {
    "kube_job_labels",
    "kube_pod_labels",
    "kube_job_status_active",
    "kube_job_status_succeeded",
    "kube_job_status_failed",
    "kube_pod_container_status_terminated_reason",
    "kube_pod_container_status_restarts_total",
    "kube_resourcequota",
    "ALERTS",
}
# Series that hold every Job or pod in the namespace. They need the managed-by join.
NEEDS_PLATFORM_FILTER = {
    "kube_job_status_active",
    "kube_job_status_succeeded",
    "kube_job_status_failed",
    "kube_pod_container_status_terminated_reason",
}
RECORDED = {"job_api:latency_sli:ratio_rate5m", "job_api:latency_slo_target:ratio"}
PROMQL_WORDS = {
    "sum",
    "min",
    "max",
    "count",
    "rate",
    "increase",
    "histogram_quantile",
    "vector",
    "or",
}


def dashboard():
    return json.loads(DASHBOARD.read_text())


def expressions():
    for panel in dashboard()["panels"]:
        for target in panel["targets"]:
            yield panel["title"], target["expr"]


def metric_names(expr):
    """Metric names in PromQL: drop strings, matchers, ranges, by-clauses."""
    expr = re.sub(r'"[^"]*"', '""', expr)
    expr = re.sub(r"\{[^}]*\}", "", expr)
    expr = re.sub(r"\[[^\]]*\]", "", expr)
    expr = re.sub(r"\b(by|on|group_left)\s*\([^)]*\)", "", expr)
    return set(re.findall(r"[A-Za-z_:][A-Za-z0-9_:]*", expr)) - PROMQL_WORDS


def test_the_committed_file_is_what_the_generator_produces():
    assert DASHBOARD.read_text() == gen.render()
    assert gen.main(["--check"]) == 0


def test_is_valid_json_with_identity_and_refresh():
    data = dashboard()
    assert data["uid"] == "job-api"
    assert data["title"] == "Job API"
    assert data["panels"]


def test_panel_ids_are_unique_integers():
    ids = [p["id"] for p in dashboard()["panels"]]
    assert all(isinstance(i, int) for i in ids)
    assert len(ids) == len(set(ids))


def test_panels_fit_the_24_column_grid_without_overlap():
    boxes = []
    for panel in dashboard()["panels"]:
        g = panel["gridPos"]
        assert g["w"] > 0 and g["h"] > 0 and g["x"] >= 0 and g["y"] >= 0
        assert g["x"] + g["w"] <= 24, panel["title"]
        boxes.append((panel["title"], g["x"], g["y"], g["x"] + g["w"], g["y"] + g["h"]))
    for i, (name_a, ax0, ay0, ax1, ay1) in enumerate(boxes):
        for name_b, bx0, by0, bx1, by1 in boxes[i + 1 :]:
            separate = ax1 <= bx0 or bx1 <= ax0 or ay1 <= by0 or by1 <= ay0
            assert separate, f"{name_a} overlaps {name_b}"


def test_every_query_uses_only_known_metric_names():
    known = APP_METRICS | OTHER_METRICS | CLUSTER_METRICS | RECORDED
    for title, expr in expressions():
        unknown = metric_names(expr) - known
        assert not unknown, f"{title}: {sorted(unknown)}"


def test_the_metric_name_check_catches_a_typo():
    assert metric_names('sum(rate(jobs_submited_total{job="x"}[1m])) * 60') == {
        "jobs_submited_total"
    }
    assert metric_names('sum by (le) (rate(a_bucket{x="y"}[$__rate_interval]))') == {"a_bucket"}


def test_every_contract_metric_is_shown_somewhere():
    used = set().union(*(metric_names(expr) for _, expr in expressions()))
    assert APP_METRICS - {"http_request_duration_seconds_bucket"} <= used
    assert "http_request_duration_seconds_bucket" in used
    assert OTHER_METRICS | CLUSTER_METRICS | RECORDED <= used


def test_recorded_series_are_defined_by_the_chart():
    (rule_object,) = of_kind(render(), "PrometheusRule")
    defined = {
        r["record"] for g in rule_object["spec"]["groups"] for r in g["rules"] if "record" in r
    }
    assert RECORDED <= defined


def test_the_datasource_is_the_uid_that_kube_prometheus_stack_provisions():
    data = dashboard()
    assert data["templating"]["list"][0]["datasource"]["uid"] == "prometheus"
    for panel in data["panels"]:
        assert panel["datasource"]["uid"] == "prometheus", panel["title"]
        assert {t["datasource"]["uid"] for t in panel["targets"]} == {"prometheus"}


def test_the_panels_asked_for_exist():
    titles = " | ".join(p["title"] for p in dashboard()["panels"]).lower()
    for wanted in (
        "api targets up",
        "available replicas",
        "request rate by status",
        "latency p50 and p95",
        "latency sli against the slo target",
        "jobs per minute",
        "submission errors and rejections",
        "s3 upload errors",
        "kubernetes api reachable",
        "alerts firing",
        "quota used",
        "api restarts",
        "jobs by state",
        "failed job containers by reason",
    ):
        assert wanted in titles, wanted


@pytest.mark.skipif(shutil.which("promtool") is None, reason="promtool is not installed")
def test_every_query_parses_as_promql():
    for title, expr in expressions():
        plain = expr.replace("$__rate_interval", "1m").replace("$namespace", "jobs")
        result = subprocess.run(
            ["promtool", "--experimental", "promql", "format", plain],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"{title}: {result.stderr}"


def test_job_and_pod_series_are_limited_to_platform_jobs():
    """kube-state-metrics reports every Job in the namespace, the bucket Job too."""
    for title, expr in expressions():
        if metric_names(expr) & NEEDS_PLATFORM_FILTER:
            assert 'label_app_kubernetes_io_managed_by="jobplatform"' in expr, title


def test_kube_state_metrics_exports_the_label_the_filter_needs():
    values = yaml.safe_load((ROOT / "environment" / "monitoring-values.yaml").read_text())
    allow = values["kube-state-metrics"]["metricLabelsAllowlist"]
    assert "jobs=[app.kubernetes.io/managed-by]" in allow
    assert "pods=[app.kubernetes.io/managed-by]" in allow


def test_count_panels_show_zero_instead_of_no_data():
    for panel in dashboard()["panels"]:
        counts = ("Alerts firing", "API restarts, last hour", "Jobs active")
        if panel["type"] == "stat" and panel["title"] in counts:
            assert panel["targets"][0]["expr"].endswith("or vector(0)"), panel["title"]
