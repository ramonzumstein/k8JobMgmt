import json

import yaml
from helm_util import ROOT, of_kind, render

DASHBOARD = ROOT / "helm" / "job-api" / "files" / "dashboard.json"


def maps(*args, **kwargs):
    return of_kind(render(*args, **kwargs), "ConfigMap")


def dashboard_maps(*args, **kwargs):
    return [m for m in maps(*args, **kwargs) if "grafana_dashboard" in m["metadata"]["labels"]]


def test_one_labelled_configmap_with_the_dashboard_json():
    (cm,) = dashboard_maps()
    assert cm["metadata"]["name"] == "job-api-dashboard"
    assert cm["metadata"]["labels"]["grafana_dashboard"] == "1"
    assert cm["metadata"]["labels"]["app.kubernetes.io/name"] == "job-api"
    (content,) = cm["data"].values()
    assert json.loads(content) == json.loads(DASHBOARD.read_text())


def test_disabled_renders_nothing():
    assert dashboard_maps("--set", "dashboard.enabled=false") == []


def test_stays_below_the_configmap_size_limit_and_in_the_release_namespace():
    (cm,) = dashboard_maps(namespace="team-a")
    assert sum(len(v) for v in cm["data"].values()) < 900_000
    assert cm["metadata"].get("namespace", "team-a") == "team-a"


def test_name_follows_the_release():
    (cm,) = dashboard_maps(release="other")
    assert cm["metadata"]["name"] == "other-job-api-dashboard"


def test_label_matches_what_the_monitoring_stack_loads():
    values = yaml.safe_load((ROOT / "environment" / "monitoring-values.yaml").read_text())
    sidecar = values["grafana"]["sidecar"]["dashboards"]
    (cm,) = dashboard_maps()
    assert cm["metadata"]["labels"][sidecar["label"]] == sidecar["labelValue"]
    assert sidecar["searchNamespace"] == "ALL"
    # No override. Chart default (prometheus) applies.
    assert "datasources" not in values["grafana"]["sidecar"]
