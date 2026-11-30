"""Settings from the environment. Credentials come from a Secret, not from the image."""

import os
from collections.abc import Mapping
from dataclasses import dataclass

from jobcore.config import DEFAULT_JOB_IMAGE


class ConfigError(Exception):
    pass


def _required(env: Mapping[str, str], key: str) -> str:
    value = env.get(key)
    if not value:
        raise ConfigError(f"missing required environment variable {key}")
    return value


def _int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"environment variable {key} must be an integer, got {raw!r}") from None


def _bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    if raw.lower() in ("1", "true", "yes", "on"):
        return True
    if raw.lower() in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"environment variable {key} must be true or false, got {raw!r}")


@dataclass(frozen=True)
class Settings:
    namespace: str
    s3_endpoint: str
    s3_bucket: str
    s3_access_key: str
    s3_secret_key: str
    s3_region: str = "us-east-1"
    job_image: str = DEFAULT_JOB_IMAGE
    job_ttl_seconds: int = 3600
    job_backoff_limit: int = 0
    job_active_deadline_seconds: int = 3600
    job_service_account: str = "job-runner"
    job_cpu_request: str = "50m"
    job_memory_request: str = "32Mi"
    job_cpu_limit: str = "500m"
    job_memory_limit: str = "256Mi"
    job_tmp_size_limit: str = "64Mi"
    claim_timeout_seconds: int = 120
    resync_seconds: int = 30
    pod_name: str = "local"
    log_level: str = "INFO"
    # Authentication (D23). Off only for local runs and tests that do not test it.
    auth_enabled: bool = True
    auth_audience: str = "job-api"
    auth_cache_seconds: int = 30

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        return cls(
            namespace=_required(env, "JOB_NAMESPACE"),
            s3_endpoint=_required(env, "S3_ENDPOINT"),
            s3_bucket=_required(env, "S3_BUCKET"),
            s3_access_key=_required(env, "S3_ACCESS_KEY"),
            s3_secret_key=_required(env, "S3_SECRET_KEY"),
            s3_region=env.get("S3_REGION", "us-east-1"),
            job_image=env.get("JOB_IMAGE", DEFAULT_JOB_IMAGE),
            job_ttl_seconds=_int(env, "JOB_TTL_SECONDS", 3600),
            job_backoff_limit=_int(env, "JOB_BACKOFF_LIMIT", 0),
            job_active_deadline_seconds=_int(env, "JOB_ACTIVE_DEADLINE_SECONDS", 3600),
            job_service_account=env.get("JOB_SERVICE_ACCOUNT", "job-runner"),
            job_cpu_request=env.get("JOB_CPU_REQUEST", "50m"),
            job_memory_request=env.get("JOB_MEMORY_REQUEST", "32Mi"),
            job_cpu_limit=env.get("JOB_CPU_LIMIT", "500m"),
            job_memory_limit=env.get("JOB_MEMORY_LIMIT", "256Mi"),
            job_tmp_size_limit=env.get("JOB_TMP_SIZE_LIMIT", "64Mi"),
            claim_timeout_seconds=_int(env, "CLAIM_TIMEOUT_SECONDS", 120),
            resync_seconds=_int(env, "RESYNC_SECONDS", 30),
            pod_name=env.get("POD_NAME", "local"),
            log_level=env.get("LOG_LEVEL", "INFO"),
            auth_enabled=_bool(env, "AUTH_ENABLED", True),
            auth_audience=env.get("AUTH_AUDIENCE", "job-api"),
            auth_cache_seconds=_int(env, "AUTH_CACHE_SECONDS", 30),
        )
