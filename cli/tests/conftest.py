import pytest
from kubernetes.config import kube_config

from fake_cluster import Cluster


@pytest.fixture(autouse=True)
def no_real_cluster(monkeypatch, tmp_path):
    """No test reaches a real cluster, whatever the kubeconfig says."""
    monkeypatch.setattr(
        kube_config, "KUBE_CONFIG_DEFAULT_LOCATION", str(tmp_path / "no-kubeconfig")
    )
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    monkeypatch.delenv("KUBECONFIG", raising=False)
    # No real token or API server either.
    for name in ("KJOB_TOKEN", "KJOB_SERVER", "KJOB_USER", "KJOB_USE_KUBECONFIG_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KJOB_TOKEN_FILE", str(tmp_path / "no-token"))


@pytest.fixture
def cluster() -> Cluster:
    return Cluster()


@pytest.fixture
def dead_cluster(monkeypatch, tmp_path):
    """Point the default kubeconfig at an API server that does not listen.

    This runs the real Kubernetes client without a cluster. Connections are refused.
    """
    path = tmp_path / "dead-kubeconfig"
    path.write_text(
        "apiVersion: v1\n"
        "kind: Config\n"
        "clusters:\n- name: dead\n  cluster: {server: 'http://127.0.0.1:1'}\n"
        "contexts:\n- name: dead\n  context: {cluster: dead, user: nobody}\n"
        "current-context: dead\n"
        "users:\n- name: nobody\n  user: {}\n"
    )
    monkeypatch.setattr(kube_config, "KUBE_CONFIG_DEFAULT_LOCATION", str(path))
    return path
