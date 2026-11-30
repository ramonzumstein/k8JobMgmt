#!/usr/bin/env python3
"""Generate the Grafana dashboard for job-api (helm/job-api/files/dashboard.json).

Run `scripts/gen_dashboard.py` to rewrite the file.
Run `scripts/gen_dashboard.py --check` to fail when the committed file differs.
"""

import argparse
import json
import sys
from pathlib import Path

OUTPUT = Path(__file__).resolve().parents[1] / "helm" / "job-api" / "files" / "dashboard.json"

# Uid from kube-prometheus-stack (grafana.sidecar.datasources.uid).
DATASOURCE = {"type": "prometheus", "uid": "prometheus"}

APP = 'job="job-api", namespace="$namespace"'
DEPLOYMENT = 'deployment="job-api", namespace="$namespace"'
ROUTES = 'route!~"/health|/metrics"'
RATE = "$__rate_interval"

# Exclude probe and scrape routes. They are not user traffic.
REQUESTS = f"http_request_duration_seconds_count{{{APP}, {ROUTES}}}"
BUCKETS = f"http_request_duration_seconds_bucket{{{APP}, {ROUTES}}}"
SLI = 'job_api:latency_sli:ratio_rate5m{namespace="$namespace"}'

# Job execution row. kube-state-metrics reports every Job and pod of the namespace.
# The managed-by join keeps platform Jobs only.
# It needs metricLabelsAllowlist in environment/monitoring-values.yaml.
NS = 'namespace="$namespace"'
PLATFORM = 'label_app_kubernetes_io_managed_by="jobplatform"'
# max by (...) drops the duplicate series while kube-state-metrics restarts.
PLATFORM_JOBS = f"max by (namespace, job_name) (kube_job_labels{{{NS}, {PLATFORM}}})"
PLATFORM_PODS = f"max by (namespace, pod) (kube_pod_labels{{{NS}, {PLATFORM}}})"
OWN_ALERTS = 'alertname=~"JobApiDown|JobSubmissionErrorsHigh|JobFailureRateHigh|JobApiLatencyHigh"'


def platform_jobs(metric, condition=""):
    inner = f"max by (namespace, job_name) ({metric}{{{NS}}}){condition}"
    return f"({inner}) * on (namespace, job_name) {PLATFORM_JOBS}"


def quota(kind):
    return f'max by (resource) (kube_resourcequota{{{NS}, resourcequota="job-api", type="{kind}"}})'


def quantile(q):
    return f"histogram_quantile({q}, sum by (le) (rate({BUCKETS}[{RATE}])))"


def per_minute(metric, by=None):
    head = f"sum by ({by}) " if by else "sum"
    return f"{head}(rate({metric}{{{APP}}}[{RATE}])) * 60"


def _target(expr, legend, ref):
    return {"datasource": DATASOURCE, "expr": expr, "legendFormat": legend, "refId": ref}


def _base(kind, title, grid, targets, description):
    x, y, w, h = grid
    return {
        "type": kind,
        "title": title,
        "description": description,
        "datasource": DATASOURCE,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [_target(e, lg, chr(ord("A") + i)) for i, (e, lg) in enumerate(targets)],
    }


def stat(title, grid, expr, description, thresholds, unit="none", mappings=None):
    panel = _base("stat", title, grid, [(expr, "")], description)
    panel["fieldConfig"] = {
        "defaults": {
            "unit": unit,
            "mappings": mappings or [],
            "thresholds": {
                "mode": "absolute",
                "steps": [{"color": color, "value": value} for color, value in thresholds],
            },
        },
        "overrides": [],
    }
    panel["options"] = {
        "colorMode": "background",
        "graphMode": "none",
        "reduceOptions": {"calcs": ["lastNotNull"]},
    }
    return panel


def timeseries(title, grid, targets, description, unit="none", maximum=None):
    panel = _base("timeseries", title, grid, targets, description)
    defaults = {"unit": unit, "custom": {"lineWidth": 1, "fillOpacity": 10}}
    if maximum is not None:
        defaults["max"] = maximum
        defaults["min"] = 0
    panel["fieldConfig"] = {"defaults": defaults, "overrides": []}
    panel["options"] = {"legend": {"displayMode": "list", "placement": "bottom"}}
    return panel


def build_panels():
    red, orange, green = "red", "orange", "green"
    panels = [
        stat(
            "API targets up",
            (0, 0, 6, 4),
            f"sum(up{{{APP}}})",
            "Scrape targets that answer. One per running pod.",
            [(red, None), (orange, 1), (green, 2)],
        ),
        stat(
            "Available replicas",
            (6, 0, 6, 4),
            f"sum(kube_deployment_status_replicas_available{{{DEPLOYMENT}}})",
            "Deployment replicas that are available. The JobApiDown alert needs at least 2.",
            [(red, None), (orange, 1), (green, 2)],
        ),
        stat(
            "Kubernetes API reachable",
            (12, 0, 6, 4),
            f"min(k8s_api_reachable{{{APP}}})",
            "1 when the last Kubernetes API call of every replica succeeded.",
            [(red, None), (green, 1)],
            mappings=[
                {
                    "type": "value",
                    "options": {
                        "0": {"text": "Unreachable", "color": red},
                        "1": {"text": "Reachable", "color": green},
                    },
                }
            ],
        ),
        stat(
            "Latency SLI, requests under the threshold",
            (18, 0, 6, 4),
            SLI,
            "Share of requests under the SLO threshold (500 ms), 5 minute rate, without probes.",
            [(red, None), (orange, 0.95), (green, 0.99)],
            unit="percentunit",
        ),
        timeseries(
            "Request rate by status",
            (0, 4, 8, 8),
            [(f"sum by (status) (rate({REQUESTS}[{RATE}]))", "{{status}}")],
            "Requests per second by HTTP status. Probe and scrape traffic is left out.",
            unit="reqps",
        ),
        timeseries(
            "Latency p50 and p95",
            (8, 4, 8, 8),
            [(quantile(0.5), "p50"), (quantile(0.95), "p95")],
            "Request latency from the histogram buckets, health and metrics routes left out.",
            unit="s",
        ),
        timeseries(
            "Latency SLI against the SLO target",
            (16, 4, 8, 8),
            [(SLI, "SLI"), ("job_api:latency_slo_target:ratio", "SLO target")],
            "Recording rules from the chart. The SLI should stay above the target.",
            unit="percentunit",
            maximum=1,
        ),
        timeseries(
            "Jobs per minute",
            (0, 12, 8, 8),
            [
                (per_minute("jobs_submitted_total"), "submitted"),
                (per_minute("jobs_completed_total"), "completed"),
                (per_minute("jobs_failed_total"), "failed"),
            ],
            "Jobs created, completed and failed, summed over all replicas.",
        ),
        timeseries(
            "Submission errors and rejections per minute",
            (8, 12, 8, 8),
            [
                (per_minute("job_submission_errors_total", by="reason"), "error: {{reason}}"),
                (per_minute("job_submission_rejected_total", by="reason"), "rejected: {{reason}}"),
            ],
            "Errors are platform problems and drive the alert. Rejections are client mistakes.",
        ),
        timeseries(
            "S3 upload errors per minute",
            (16, 12, 8, 8),
            [(per_minute("s3_upload_errors_total"), "upload errors")],
            "Failed artifact uploads. The watcher retries them.",
        ),
        stat(
            "Alerts firing",
            (0, 20, 6, 4),
            f'count(ALERTS{{alertstate="firing", {OWN_ALERTS}}}) or vector(0)',
            "Firing alerts of this chart. See the Prometheus alerts page for details.",
            [(green, None), (red, 1)],
        ),
        stat(
            "Quota used",
            (6, 20, 6, 4),
            f"{quota('used')} / {quota('hard')}",
            "ResourceQuota job-api. Full Job quota means POST /jobs answers 429.",
            [(green, None), (orange, 0.8), (red, 0.95)],
            unit="percentunit",
        ),
        stat(
            "API restarts, last hour",
            (12, 20, 6, 4),
            "sum(max by (namespace, pod) (increase(kube_pod_container_status_restarts_total"
            f'{{{NS}, container="job-api"}}[1h]))) or vector(0)',
            "Container restarts of the API pods. Restarts point to crashes or memory limits.",
            [(green, None), (orange, 1), (red, 3)],
        ),
        stat(
            "Jobs active",
            (18, 20, 6, 4),
            f"sum({platform_jobs('kube_job_status_active')}) or vector(0)",
            "Platform Jobs with a pod that is pending or running now.",
            [(green, None)],
        ),
        timeseries(
            "Jobs by state",
            (0, 24, 12, 8),
            [
                (f"sum({platform_jobs('kube_job_status_active')}) or vector(0)", "active"),
                (
                    f"count({platform_jobs('kube_job_status_succeeded', ' > 0')}) or vector(0)",
                    "completed",
                ),
                (
                    f"count({platform_jobs('kube_job_status_failed', ' > 0')}) or vector(0)",
                    "failed",
                ),
            ],
            "Platform Jobs in the cluster now. Finished Jobs stay until the TTL removes them.",
        ),
        timeseries(
            "Failed job containers by reason",
            (12, 24, 12, 8),
            [
                (
                    "sum by (reason) (max by (namespace, pod, reason) "
                    f'(kube_pod_container_status_terminated_reason{{{NS}, reason!="Completed"}}) '
                    f"* on (namespace, pod) group_left() {PLATFORM_PODS})",
                    "{{reason}}",
                )
            ],
            "Job containers that ended without success. OOMKilled: memory limit too low.",
        ),
    ]
    for number, panel in enumerate(panels, start=1):
        panel["id"] = number
    return panels


def build_dashboard():
    return {
        "uid": "job-api",
        "title": "Job API",
        "tags": ["job-api"],
        "schemaVersion": 39,
        "version": 1,
        "editable": True,
        "timezone": "browser",
        "refresh": "30s",
        "time": {"from": "now-1h", "to": "now"},
        "templating": {
            "list": [
                {
                    "name": "namespace",
                    "label": "Namespace",
                    "type": "query",
                    "datasource": DATASOURCE,
                    "query": {"query": 'label_values(up{job="job-api"}, namespace)', "refId": "ns"},
                    "refresh": 2,
                    "current": {"text": "jobs", "value": "jobs"},
                }
            ]
        },
        "panels": build_panels(),
    }


def render():
    return json.dumps(build_dashboard(), indent=2) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--check", action="store_true", help="fail if the file is out of date")
    args = parser.parse_args(argv)
    text = render()
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_text() != text:
            print(f"{OUTPUT} is out of date, run scripts/gen_dashboard.py", file=sys.stderr)
            return 1
        return 0
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(text)
    print(f"wrote {OUTPUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
