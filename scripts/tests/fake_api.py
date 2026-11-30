"""Run the real API with in-memory Kubernetes fakes. Used by scripts/tests/e2e_dry_run.sh.

Usage: fake_api.py PORT ARTIFACT_DIR

A background thread plays the kubelet. Each new Job runs one second, then completes.
A Job that runs `tail /dev/zero` (the memory-hungry job of e2e.sh) fails instead.
Artifacts go to files below ARTIFACT_DIR, not S3.
"""

import json
import pathlib
import sys
import threading
import time

import uvicorn
from jobapi.app import create_app
from jobapi.config import Settings
from jobapi.logging_setup import configure_logging
from jobcore.testing import fake_k8s


class FileStore:
    def __init__(self, root: pathlib.Path) -> None:
        self._root = root

    def put_result(self, name: str, uid: str, payload: dict) -> str:
        key = f"{name}/{uid}/result.json"
        path = self._root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, sort_keys=True))
        return key


def kubelet(batch, stop: threading.Event) -> None:
    started: dict[str, float] = {}
    while not stop.is_set():
        with batch._lock:
            for name, job in list(batch.jobs.items()):
                if job.status.conditions:
                    continue
                if name not in started:
                    batch.set_running(name)
                    started[name] = time.time()
                elif time.time() - started[name] > 1.0:
                    command = job.spec.template.spec.containers[0].command
                    batch.finish(name, succeeded="tail /dev/zero" not in command)
        time.sleep(0.2)


def main() -> None:
    port = int(sys.argv[1])
    store = FileStore(pathlib.Path(sys.argv[2]))
    settings = Settings(
        namespace="jobs",
        s3_endpoint="http://unused",
        s3_bucket="job-artifacts",
        s3_access_key="unused",
        s3_secret_key="unused",
        pod_name="dry-run",
        resync_seconds=1,
    )
    configure_logging("WARNING")
    k8s, batch, _ = fake_k8s("jobs")
    stop = threading.Event()
    threading.Thread(target=kubelet, args=(batch, stop), daemon=True).start()
    app = create_app(settings, k8s=k8s, store=store, run_watcher=True)
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=port,
        access_log=False,
        log_config=None,
        timeout_graceful_shutdown=2,
    )


if __name__ == "__main__":
    main()
