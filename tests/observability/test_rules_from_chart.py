import subprocess
import sys

import pytest
import yaml
from helm_util import ROOT, load_script

SCRIPT = ROOT / "scripts" / "rules_from_chart.py"

ONE_RULE = """
apiVersion: monitoring.coreos.com/v1
kind: PrometheusRule
metadata: {name: a}
spec:
  groups:
    - name: g1
      rules:
        - alert: A
          expr: up == 0
"""


def run(text, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], input=text, capture_output=True, text=True
    )


def test_keeps_the_groups_and_drops_the_kubernetes_wrapper():
    rules = load_script("rules_from_chart").convert(ONE_RULE)
    assert rules == {"groups": [{"name": "g1", "rules": [{"alert": "A", "expr": "up == 0"}]}]}


def test_ignores_other_kinds_and_merges_several_rule_objects():
    other = ONE_RULE.replace("g1", "g2").replace("alert: A", "record: r")
    text = f"kind: Service\nmetadata: {{name: s}}\n---\n{ONE_RULE}\n---\n{other}"
    rules = load_script("rules_from_chart").convert(text)
    assert [g["name"] for g in rules["groups"]] == ["g1", "g2"]


def test_input_without_rules_is_an_error():
    with pytest.raises(ValueError, match="no PrometheusRule"):
        load_script("rules_from_chart").convert("kind: Service\nmetadata: {name: s}\n")


def test_command_line_reads_stdin_and_writes_a_file(tmp_path):
    out = tmp_path / "rules.yaml"
    result = run(ONE_RULE, "-", "-o", str(out))
    assert result.returncode == 0
    assert yaml.safe_load(out.read_text())["groups"][0]["name"] == "g1"


def test_command_line_prints_to_stdout_without_output_option():
    result = run(ONE_RULE, "-")
    assert result.returncode == 0
    assert yaml.safe_load(result.stdout)["groups"][0]["rules"][0]["alert"] == "A"


def test_command_line_reports_missing_rules_and_fails():
    result = run("kind: Service\n", "-")
    assert result.returncode == 1
    assert "no PrometheusRule" in result.stderr
    assert result.stdout == ""
