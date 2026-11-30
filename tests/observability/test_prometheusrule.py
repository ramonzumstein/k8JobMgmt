import pytest
from helm_util import load_script, of_kind, render, render_text

ALERTS = {"JobApiDown", "JobSubmissionErrorsHigh", "JobFailureRateHigh", "JobApiLatencyHigh"}
RECORDS = {"job_api:latency_sli:ratio_rate5m", "job_api:latency_slo_target:ratio"}


def rule_objects(*args, **kwargs):
    return of_kind(render(*args, **kwargs), "PrometheusRule")


def rules(*args, **kwargs):
    """All chart rules, by alert or record name."""
    (obj,) = rule_objects(*args, **kwargs)
    return {r.get("alert") or r["record"]: r for g in obj["spec"]["groups"] for r in g["rules"]}


def test_renders_one_rule_object_with_the_four_alerts_and_two_recording_rules():
    (obj,) = rule_objects()
    assert obj["apiVersion"] == "monitoring.coreos.com/v1"
    assert obj["metadata"]["name"] == "job-api"
    assert [g["name"] for g in obj["spec"]["groups"]] == ["job-api.alerts", "job-api.slo"]
    assert set(rules()) == ALERTS | RECORDS


def test_disabled_renders_nothing():
    assert rule_objects("--set", "prometheusRule.enabled=false") == []


def test_standard_labels_and_the_label_for_a_selecting_prometheus():
    (obj,) = rule_objects("--set", "prometheusRule.labels.release=kube-prometheus-stack")
    labels = obj["metadata"]["labels"]
    assert labels["app.kubernetes.io/name"] == "job-api"
    assert labels["release"] == "kube-prometheus-stack"


@pytest.mark.parametrize("name", sorted(ALERTS))
def test_every_alert_has_severity_and_runbook_style_annotations(name):
    alert = rules()[name]
    assert alert["labels"]["severity"] in {"warning", "critical"}
    assert alert["annotations"]["summary"]
    description = alert["annotations"]["description"]
    assert "Likely cause" in description
    assert "First check" in description


def test_prometheus_template_variables_survive_helm():
    alert = rules()["JobSubmissionErrorsHigh"]
    assert "{{ $labels.reason }}" in alert["annotations"]["summary"]
    assert "{{ $labels.reason }}" in alert["annotations"]["description"]


def test_api_down_covers_down_targets_lost_replicas_and_missing_series():
    alert = rules()["JobApiDown"]
    expr = alert["expr"]
    assert 'up{job="job-api", namespace="jobs"} == 0' in expr
    assert (
        'sum(kube_deployment_status_replicas_available{deployment="job-api", namespace="jobs"}) < 2'
        in expr
    )
    assert 'absent(up{job="job-api", namespace="jobs"})' in expr
    assert alert["for"] == "2m"
    assert alert["labels"]["severity"] == "critical"


def test_submission_errors_use_only_the_platform_error_metric():
    alert = rules()["JobSubmissionErrorsHigh"]
    assert "job_submission_errors_total" in alert["expr"]
    assert "rejected" not in alert["expr"]
    assert "[5m]" in alert["expr"]
    assert alert["for"] == "5m"


def test_failure_rate_has_a_minimum_job_count_and_no_division():
    alert = rules()["JobFailureRateHigh"]
    assert "/" not in alert["expr"]
    assert "> 0.2 *" in alert["expr"]
    assert ">= 5" in alert["expr"]
    assert alert["expr"].count("[15m]") == 5
    assert alert["for"] == "5m"
    assert alert["labels"]["severity"] == "warning"


def test_recording_rule_excludes_health_and_metrics_and_uses_the_500ms_bucket():
    expr = rules()["job_api:latency_sli:ratio_rate5m"]["expr"]
    assert 'le="0.5"' in expr
    assert expr.count('route!~"/health|/metrics"') == 2
    assert "http_request_duration_seconds_bucket" in expr
    assert "http_request_duration_seconds_count" in expr


def test_slo_target_is_recorded_as_a_series():
    assert rules()["job_api:latency_slo_target:ratio"]["expr"] == "vector(0.99)"


def test_every_expression_is_limited_to_the_release_namespace_and_job():
    for name, rule in rules(namespace="team-a").items():
        if name == "job_api:latency_slo_target:ratio":
            continue
        assert 'namespace="team-a"' in rule["expr"], name
        assert 'namespace="jobs"' not in rule["expr"], name


def test_deployment_selector_follows_the_release_name():
    expr = rules(release="other")["JobApiDown"]["expr"]
    assert 'deployment="other-job-api"' in expr


def test_thresholds_are_overridable():
    overrides = [
        "--set", "prometheusRule.apiDown.for=4m",
        "--set", "prometheusRule.apiDown.minAvailableReplicas=3",
        "--set", "prometheusRule.submissionErrors.window=10m",
        "--set", "prometheusRule.submissionErrors.for=7m",
        "--set", "prometheusRule.failureRate.window=30m",
        "--set", "prometheusRule.failureRate.ratio=0.5",
        "--set", "prometheusRule.failureRate.minJobs=12",
        "--set", "prometheusRule.failureRate.for=9m",
        "--set", "prometheusRule.latency.ratio=0.9",
        "--set", "prometheusRule.latency.minRequestRate=1",
        "--set", "prometheusRule.latency.for=3m",
        "--set", "prometheusRule.slo.target=0.95",
        "--set-string", "prometheusRule.slo.threshold=1",
    ]  # fmt: skip
    r = rules(*overrides)
    assert r["JobApiDown"]["for"] == "4m"
    assert "< 3" in r["JobApiDown"]["expr"]
    assert "[10m]" in r["JobSubmissionErrorsHigh"]["expr"]
    assert r["JobSubmissionErrorsHigh"]["for"] == "7m"
    failure = r["JobFailureRateHigh"]
    assert "[30m]" in failure["expr"] and "[15m]" not in failure["expr"]
    assert "> 0.5 *" in failure["expr"] and ">= 12" in failure["expr"]
    assert failure["for"] == "9m"
    assert "More than 50%" in failure["annotations"]["summary"]
    latency = r["JobApiLatencyHigh"]
    assert "< 0.9" in latency["expr"] and ">= 1" in latency["expr"]
    assert latency["for"] == "3m"
    assert r["job_api:latency_slo_target:ratio"]["expr"] == "vector(0.95)"
    assert 'le="1"' in r["job_api:latency_sli:ratio_rate5m"]["expr"]


def test_the_converter_turns_the_rendered_object_into_a_promtool_rule_file():
    converted = load_script("rules_from_chart").convert(render_text())
    (obj,) = rule_objects()
    assert converted == {"groups": obj["spec"]["groups"]}
