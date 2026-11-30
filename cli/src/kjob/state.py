"""State per call: namespace, context, clients, token, injectable time sources."""

import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import click
from jobcore.client import K8sJobs

from kjob.api import JobApi, Transport, urllib_transport
from kjob.formatting import one_line

DEFAULT_NAMESPACE = "jobs"
DEFAULT_SERVER = "http://jobs.localtest.me"
DEFAULT_TOKEN_FILE = "~/.config/kjob/token"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def token_file_path() -> Path:
    return Path(os.environ.get("KJOB_TOKEN_FILE") or DEFAULT_TOKEN_FILE).expanduser()


def kubeconfig_bearer_token(context: str | None) -> str | None:
    """Bearer token of the kubeconfig user, if it has one (token, OIDC or exec plugin).

    Kind's kubeconfig uses a client certificate, which cannot be forwarded: None then.
    """
    try:
        from kubernetes import client, config

        configuration = client.Configuration()
        config.load_kube_config(context=context, client_configuration=configuration)
    except Exception:
        return None
    value = (configuration.api_key or {}).get("authorization", "")
    scheme, _, token = value.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


@dataclass
class State:
    namespace: str = DEFAULT_NAMESPACE
    context: str | None = None
    server: str = DEFAULT_SERVER
    token: str | None = None  # --token or KJOB_TOKEN
    k8s: K8sJobs | None = None
    transport: Transport = field(default=urllib_transport)
    # Tests replace these three. `wait` and the age column then need no real time.
    sleep: Callable[[float], None] = field(default=time.sleep)
    clock: Callable[[], float] = field(default=time.monotonic)
    now: Callable[[], datetime] = field(default=_utcnow)
    # Tests replace this. None means: read the kubeconfig.
    kubeconfig_token: Callable[[str | None], str | None] = field(default=kubeconfig_bearer_token)

    def client(self) -> K8sJobs:
        """Connect on first use. `--help` and usage errors never read the kubeconfig."""
        if self.k8s is None:
            try:
                self.k8s = K8sJobs.from_environment(self.namespace, self.context)
            except Exception as exc:  # Kubeconfig missing, unreadable, or lacks the context.
                raise click.ClickException(
                    f"cannot load the Kubernetes configuration: {one_line(exc)}"
                ) from exc
        return self.k8s

    def api_token(self) -> str | None:
        """KJOB_TOKEN or --token, then the token file of `kjob login`.

        The kubeconfig's bearer token is a credential for the Kubernetes API. It is sent to
        the job API only when KJOB_USE_KUBECONFIG_TOKEN=1, for clusters whose identity
        provider issues tokens with the audience job-api.
        """
        if self.token:
            return self.token
        path = token_file_path()
        if path.is_file():
            value = path.read_text().strip()
            if value:
                return value
        if os.environ.get("KJOB_USE_KUBECONFIG_TOKEN") == "1":
            return self.kubeconfig_token(self.context)
        return None

    def api(self) -> JobApi:
        return JobApi(self.server, self.api_token(), transport=self.transport, sleep=self.sleep)
