"""Run the API under real uvicorn with an in-memory Kubernetes fake. No cluster needed.

Checks real HTTP, JSON logs and SIGTERM shutdown.
Usage: python application/scripts/smoke_uvicorn.py [port]
"""

import sys

import uvicorn

from jobapi.app import create_app
from jobapi.config import Settings
from jobapi.logging_setup import configure_logging
from jobcore.testing import fake_k8s


class MemoryStore:
    def put_result(self, name: str, uid: str, payload: dict) -> str:
        return f"{name}/{uid}/result.json"


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 18080
    settings = Settings(
        namespace="jobs",
        s3_endpoint="http://unused",
        s3_bucket="job-artifacts",
        s3_access_key="unused",
        s3_secret_key="unused",
        pod_name="smoke",
        resync_seconds=1,
    )
    configure_logging("INFO")
    k8s, _, _ = fake_k8s("jobs")
    app = create_app(settings, k8s=k8s, store=MemoryStore(), run_watcher=True)
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=port,
        access_log=False,
        log_config=None,
        timeout_graceful_shutdown=5,
    )


if __name__ == "__main__":
    main()
