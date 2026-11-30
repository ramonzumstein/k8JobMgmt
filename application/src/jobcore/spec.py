"""Check names and commands. Hash requests. Build Jobs."""

import hashlib
import json
import re

from kubernetes import client

from jobcore.config import JobDefaults
from jobcore.constants import (
    ANN_COMMAND,
    ANN_OWNER,
    ANN_REQUEST_HASH,
    LABEL_MANAGED_BY,
    LABEL_OWNER,
    MANAGED_BY_VALUE,
)
from jobcore.errors import InvalidRequest

NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
MAX_NAME_LENGTH = 63
MAX_COMMAND_LENGTH = 4096


def validate_name(name: str) -> str:
    if not isinstance(name, str) or not name or len(name) > MAX_NAME_LENGTH:
        raise InvalidRequest(f"name must be 1 to {MAX_NAME_LENGTH} characters")
    if not NAME_RE.match(name):
        raise InvalidRequest(
            "name must consist of lowercase letters, digits and '-', "
            "and start and end with a letter or digit"
        )
    return name


def validate_command(command: str) -> str:
    if not isinstance(command, str) or not command.strip():
        raise InvalidRequest("command must not be empty")
    if len(command) > MAX_COMMAND_LENGTH:
        raise InvalidRequest(f"command must be at most {MAX_COMMAND_LENGTH} characters")
    if "\x00" in command:
        raise InvalidRequest("command must not contain NUL characters")
    return command


def request_hash(command: str) -> str:
    """Hash the client fields only.

    Server defaults (image, TTL, backoff limit) are not in the hash.
    A rolling upgrade can change a default. A retry must not get a conflict then.
    """
    payload = json.dumps({"command": command}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


_LABEL_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")


def owner_label(user: str) -> str:
    """Label-safe form of a user name. Example: system:serviceaccount:ns:alice -> ...ns.alice.

    Label values allow 63 characters of [A-Za-z0-9._-], starting and ending alphanumeric.
    Longer names keep their end (the most specific part) and a short hash.
    """
    value = _LABEL_UNSAFE.sub(".", user).strip("._-")
    if len(value) > 63:
        digest = hashlib.sha256(user.encode()).hexdigest()[:8]
        value = f"{digest}.{value[-54:]}".strip("._-")
    return value or "unknown"


def build_job(
    name: str, command: str, defaults: JobDefaults, owner: str | None = None
) -> client.V1Job:
    validate_name(name)
    validate_command(command)
    labels = {LABEL_MANAGED_BY: MANAGED_BY_VALUE}
    annotations = {ANN_REQUEST_HASH: request_hash(command), ANN_COMMAND: command}
    job_labels = dict(labels)
    if owner:
        annotations[ANN_OWNER] = owner
        job_labels[LABEL_OWNER] = owner_label(owner)
    container = client.V1Container(
        name="job",
        image=defaults.image,
        command=["sh", "-c", command],
        resources=client.V1ResourceRequirements(
            requests={"cpu": defaults.cpu_request, "memory": defaults.memory_request},
            limits={"cpu": defaults.cpu_limit, "memory": defaults.memory_limit},
        ),
        security_context=client.V1SecurityContext(
            allow_privilege_escalation=False,
            read_only_root_filesystem=True,
            capabilities=client.V1Capabilities(drop=["ALL"]),
        ),
        volume_mounts=[client.V1VolumeMount(name="tmp", mount_path="/tmp")],
    )
    pod_spec = client.V1PodSpec(
        restart_policy="Never",
        service_account_name=defaults.service_account_name,
        automount_service_account_token=False,
        security_context=client.V1PodSecurityContext(
            run_as_non_root=True,
            run_as_user=65534,
            run_as_group=65534,
            seccomp_profile=client.V1SeccompProfile(type="RuntimeDefault"),
        ),
        containers=[container],
        volumes=[
            client.V1Volume(
                name="tmp",
                empty_dir=client.V1EmptyDirVolumeSource(size_limit=defaults.tmp_size_limit),
            )
        ],
    )
    return client.V1Job(
        api_version="batch/v1",
        kind="Job",
        metadata=client.V1ObjectMeta(
            name=name,
            namespace=defaults.namespace,
            labels=job_labels,
            annotations=annotations,
        ),
        spec=client.V1JobSpec(
            backoff_limit=defaults.backoff_limit,
            ttl_seconds_after_finished=defaults.ttl_seconds_after_finished,
            active_deadline_seconds=defaults.active_deadline_seconds,
            template=client.V1PodTemplateSpec(
                metadata=client.V1ObjectMeta(labels=labels),
                spec=pod_spec,
            ),
        ),
    )
