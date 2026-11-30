"""Defaults for every Job the platform creates."""

from dataclasses import dataclass

# Pinned by digest (multi-arch index). A moved tag cannot change what every Job runs.
DEFAULT_JOB_IMAGE = (
    "busybox:1.37@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec"
)


@dataclass(frozen=True)
class JobDefaults:
    namespace: str
    image: str = DEFAULT_JOB_IMAGE
    ttl_seconds_after_finished: int = 3600
    backoff_limit: int = 0
    active_deadline_seconds: int = 3600
    service_account_name: str = "job-runner"
    cpu_request: str = "50m"
    memory_request: str = "32Mi"
    cpu_limit: str = "500m"
    memory_limit: str = "256Mi"
    # Size limit of the /tmp emptyDir. Kubernetes evicts the pod above it.
    tmp_size_limit: str = "64Mi"
