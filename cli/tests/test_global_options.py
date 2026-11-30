import pytest
from click.testing import CliRunner
from jobcore.client import K8sJobs

from fake_cluster import Cluster
from kjob.cli import main

# A read command: it connects to Kubernetes. Writes go to the job API (test_api_writes.py).
CREATE = ["list"]


@pytest.fixture
def connections(monkeypatch):
    """Replace K8sJobs.from_environment. Record (namespace, context). Return a fake."""
    cluster = Cluster()
    calls = []

    def from_environment(cls, namespace, context=None):
        calls.append((namespace, context))
        return cluster.k8s

    monkeypatch.setattr(K8sJobs, "from_environment", classmethod(from_environment))
    return calls


def invoke(*args, env=None):
    return CliRunner().invoke(main, list(args), env=env, prog_name="kjob")


def test_the_default_namespace_is_jobs(connections):
    invoke(*CREATE, env={"KJOB_NAMESPACE": None})
    assert connections == [("jobs", None)]


def test_the_namespace_comes_from_the_environment(connections):
    invoke(*CREATE, env={"KJOB_NAMESPACE": "team-a"})
    assert connections == [("team-a", None)]


def test_the_namespace_option_beats_the_environment(connections):
    invoke("-n", "staging", *CREATE, env={"KJOB_NAMESPACE": "team-a"})
    invoke("--namespace", "other", *CREATE)
    assert connections == [("staging", None), ("other", None)]


def test_the_context_option_reaches_the_kubeconfig_loader(connections):
    invoke("--context", "kind-jobplatform", *CREATE)
    assert connections == [("jobs", "kind-jobplatform")]


def test_help_and_version_never_connect(connections):
    assert invoke("--help").exit_code == 0
    assert invoke("create", "--help").exit_code == 0
    version = invoke("--version")
    assert version.exit_code == 0
    assert version.stdout == "kjob, version 0.1.0\n"
    assert connections == []


def test_help_lists_every_command_and_the_environment_variable():
    out = invoke("--help").stdout
    for command in ("create", "list", "inspect", "delete", "logs", "wait", "login"):
        assert f"  {command} " in out
    assert "KJOB_NAMESPACE" in out
    assert "KJOB_SERVER" in out and "KJOB_TOKEN" in out
    assert "--context" in out


def test_a_missing_kubeconfig_fails_in_one_line():
    result = invoke(*CREATE)
    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr.startswith("Error: cannot load the Kubernetes configuration: ")
    assert len(result.stderr.splitlines()) == 1


def test_an_unknown_context_fails_in_one_line(dead_cluster):
    result = invoke("--context", "nosuch", *CREATE)
    assert result.exit_code == 1
    assert result.stderr.startswith("Error: cannot load the Kubernetes configuration: ")
    assert len(result.stderr.splitlines()) == 1


@pytest.mark.parametrize(
    "args",
    [
        ["list"],
        ["inspect", "job-123"],
        ["logs", "job-123"],
        ["wait", "job-123"],
    ],
)
def test_an_unreachable_cluster_gives_exit_code_1_and_one_line(dead_cluster, args):
    result = invoke(*args)
    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr.startswith("Error: Kubernetes unavailable: ")
    assert len(result.stderr.splitlines()) == 1
