import re

import yaml
from helm_util import ROOT, of_kind, render

DOC = (ROOT / "docs" / "monitoring.md").read_text()
VALUES = yaml.safe_load((ROOT / "helm" / "job-api" / "values.yaml").read_text())
MAKEFILE = (ROOT / "Makefile").read_text()
E2E = (ROOT / "scripts" / "e2e_observability.sh").read_text()


def rule_names():
    (obj,) = of_kind(render(), "PrometheusRule")
    return [r.get("alert") or r["record"] for g in obj["spec"]["groups"] for r in g["rules"]]


def test_the_page_names_every_alert_and_recording_rule_of_the_chart():
    for name in rule_names():
        assert f"`{name}`" in DOC or f"`{name}." in DOC, name


def test_every_value_key_in_the_page_exists_in_values_yaml():
    keys = set(
        re.findall(r"`((?:prometheusRule|serviceMonitor|dashboard)\.[A-Za-z.]+?)(?:=[^`]*)?`", DOC)
    )
    keys |= set(re.findall(r"--set ((?:prometheusRule|serviceMonitor|dashboard)\.[A-Za-z.]+)", DOC))
    assert len(keys) >= 12
    for key in keys:
        node = VALUES
        for part in key.split("."):
            if node == {}:
                break  # free-form map, like labels
            assert part in node, key
            node = node[part]


def test_every_make_target_in_the_page_exists():
    targets = set(re.findall(r"`make ([a-z0-9-]+)", DOC))
    assert {
        "chart-rules-test",
        "chart-schema-check",
        "dashboard-gen",
        "e2e-observability",
    } <= targets
    for target in targets - {"cluster-up"}:
        assert re.search(rf"^{target}:", MAKEFILE, re.M), target


def test_the_service_names_in_the_page_match_the_check_script():
    for service in ("kube-prometheus-stack-prometheus", "kube-prometheus-stack-grafana"):
        assert service in DOC
        assert service in E2E
    assert "grafana-admin" in DOC
