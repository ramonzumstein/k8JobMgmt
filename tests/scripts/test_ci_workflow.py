import pathlib
import re
import shutil
import subprocess

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "ci.yaml"
WORKFLOW = yaml.safe_load(WORKFLOW_PATH.read_text())
MAKEFILE = (ROOT / "Makefile").read_text()
VERSIONS = (ROOT / "environment" / "versions.env").read_text()
# PyYAML reads the key `on` as the boolean True.
TRIGGERS = WORKFLOW.get(True) or WORKFLOW.get("on")
TOOL_VERSION_NAMES = ("KIND_VERSION", "HELM_VERSION", "KUBECONFORM_VERSION", "PROMTOOL_VERSION")


def steps(job):
    return WORKFLOW["jobs"][job]["steps"]


def run_lines():
    for name, job in WORKFLOW["jobs"].items():
        for step in job["steps"]:
            for line in step.get("run", "").splitlines():
                yield name, line


def make_targets(line):
    """Targets of every `make` call in one shell line. VAR=value and options are skipped."""
    tokens = line.split()
    found = []
    for i, token in enumerate(tokens):
        if token != "make":
            continue
        for follow in tokens[i + 1 :]:
            if follow in ("&&", "||", ";", "|"):
                break
            if "=" in follow or follow.startswith("-"):
                continue
            found.append(follow)
    return found


def makefile_targets():
    return set(re.findall(r"^([a-z][a-z0-9-]*):(?!=)", MAKEFILE, re.M))


def test_the_four_jobs_exist():
    assert set(WORKFLOW["jobs"]) == {"python", "chart", "image", "e2e"}


def test_every_make_target_the_workflow_calls_exists_in_the_makefile():
    called = {t for _, line in run_lines() for t in make_targets(line)}
    assert {
        "app-test",
        "cli-test",
        "scripts-test",
        "chart-lint",
        "e2e",
        "e2e-observability",
    } <= called
    assert called - makefile_targets() == set()


def test_make_target_parser_skips_variables_and_options():
    assert make_targets("run: make app-build IMAGE=x") == ["app-build"]
    assert make_targets("GRAFANA=false make -n a b && make c") == ["a", "b", "c"]
    assert make_targets("echo make") == []


def test_every_action_is_pinned_to_a_major_version():
    uses = [s["uses"] for job in WORKFLOW["jobs"].values() for s in job["steps"] if "uses" in s]
    assert uses
    for ref in uses:
        assert re.fullmatch(r"actions/[a-z-]+@v\d+", ref), ref


def test_every_setup_python_caches_pip_with_dependency_paths():
    for name, job in WORKFLOW["jobs"].items():
        for step in job["steps"]:
            if step.get("uses", "").startswith("actions/setup-python"):
                assert step["with"]["cache"] == "pip", name
                assert "application/pyproject.toml" in step["with"]["cache-dependency-path"], name


def test_python_job_runs_lint_and_tests_for_application_cli_and_scripts():
    text = " ".join(s.get("run", "") for s in steps("python"))
    for target in ("app-lint", "app-test", "cli-lint", "cli-test", "scripts-lint", "scripts-test"):
        assert target in text
    assert "readme-check" in text


def test_chart_job_runs_lint_tests_schema_and_rule_checks():
    text = " ".join(s.get("run", "") for s in steps("chart"))
    for target in (
        "chart-test",
        "chart-lint",
        "chart-schema-check",
        "chart-rules-test",
        "obs-tools",
    ):
        assert target in text


def test_image_job_builds_the_image():
    assert "make app-build" in " ".join(s.get("run", "") for s in steps("image"))


def test_e2e_runs_on_push_to_main_and_manual_dispatch_only():
    condition = WORKFLOW["jobs"]["e2e"]["if"]
    assert "workflow_dispatch" in condition
    assert "refs/heads/main" in condition and "push" in condition
    assert "pull_request" not in condition
    assert "workflow_dispatch" in TRIGGERS and TRIGGERS["push"]["branches"] == ["main"]


def test_e2e_runs_the_environment_deploy_and_both_checks_in_order():
    calls = [
        t
        for s in steps("e2e")
        for line in s.get("run", "").splitlines()
        for t in make_targets(line)
    ]
    assert calls == ["cluster-up", "verify-env", "build-deploy", "e2e", "e2e-observability"]


def test_tool_versions_come_from_versions_env_and_are_not_repeated():
    text = WORKFLOW_PATH.read_text()
    for name in TOOL_VERSION_NAMES:
        value = re.search(rf"^{name}=(\S+)$", VERSIONS, re.M).group(1)
        assert value not in text, f"{name}={value} is hard-coded in the workflow"
    for name in ("KIND_VERSION", "HELM_VERSION"):
        assert f"${{{name}}}" in text


def test_workflow_has_read_only_token_permissions():
    assert WORKFLOW["permissions"] == {"contents": "read"}


@pytest.mark.skipif(shutil.which("actionlint") is None, reason="actionlint is not on PATH")
def test_actionlint_accepts_the_workflow():
    done = subprocess.run(
        ["actionlint", str(WORKFLOW_PATH)], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stdout + done.stderr
