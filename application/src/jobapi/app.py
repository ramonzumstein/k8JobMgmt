"""FastAPI application (D5, D19, D20)."""

import logging
import re
import threading
import time
import uuid
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from jobapi.auth import Authenticator, Caller
from jobapi.config import Settings
from jobapi.logging_setup import request_id_var
from jobapi.metrics import CONTENT_TYPE, Metrics
from jobapi.s3 import ArtifactStore
from jobapi.service import JobService
from jobapi.watcher import CompletionWatcher
from jobcore.client import K8sJobs
from jobcore.config import JobDefaults
from jobcore.errors import (
    Conflict,
    Forbidden,
    InvalidRequest,
    JobError,
    NotFound,
    QuotaExceeded,
    Unauthenticated,
    Unavailable,
)

log = logging.getLogger(__name__)

RETRY_AFTER_SECONDS = "5"
# Quota frees up when Jobs end and the TTL removes them. Retry later.
QUOTA_RETRY_AFTER_SECONDS = "10"


# Same limit as the Ingress annotation. The API does not rely on the Ingress for it.
MAX_BODY_BYTES = 16 * 1024
# A client request ID is echoed and logged. Anything else gets a fresh one.
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class CreateJobRequest(BaseModel):
    # Unknown fields are an error, not silently ignored (for example "image").
    model_config = ConfigDict(extra="forbid")

    name: str
    command: str


def error_response(
    status: int, code: str, message: str, headers: dict | None = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status, content={"error": {"code": code, "message": message}}, headers=headers
    )


async def _body_too_large(request: Request) -> bool:
    """True if the body exceeds MAX_BODY_BYTES. Reads it at most once, Starlette caches it."""
    if request.method not in ("POST", "PUT", "PATCH"):
        return False
    length = request.headers.get("content-length")
    if length is not None:
        try:
            return int(length) > MAX_BODY_BYTES
        except ValueError:
            return True
    return len(await request.body()) > MAX_BODY_BYTES


def create_app(
    settings: Settings,
    k8s: K8sJobs | None = None,
    store: ArtifactStore | None = None,
    run_watcher: bool = True,
) -> FastAPI:
    k8s = k8s or K8sJobs.from_environment(settings.namespace)
    store = store or ArtifactStore.from_settings(settings)
    metrics = Metrics(k8s_reachable=lambda: k8s.reachable)
    defaults = JobDefaults(
        namespace=settings.namespace,
        image=settings.job_image,
        ttl_seconds_after_finished=settings.job_ttl_seconds,
        backoff_limit=settings.job_backoff_limit,
        active_deadline_seconds=settings.job_active_deadline_seconds,
        service_account_name=settings.job_service_account,
        cpu_request=settings.job_cpu_request,
        memory_request=settings.job_memory_request,
        cpu_limit=settings.job_cpu_limit,
        memory_limit=settings.job_memory_limit,
        tmp_size_limit=settings.job_tmp_size_limit,
    )
    auth = Authenticator(
        k8s,
        metrics,
        audience=settings.auth_audience,
        cache_seconds=settings.auth_cache_seconds,
        enabled=settings.auth_enabled,
    )
    service = JobService(k8s, defaults, metrics)
    watcher = CompletionWatcher(
        k8s,
        store,
        metrics,
        pod_name=settings.pod_name,
        claim_timeout=settings.claim_timeout_seconds,
        resync_seconds=settings.resync_seconds,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        stop = threading.Event()
        thread = None
        if run_watcher:
            thread = threading.Thread(target=watcher.run, args=(stop,), name="watcher", daemon=True)
            thread.start()
        app.state.watcher_thread = thread
        yield
        stop.set()
        if thread is not None:
            # Budget: preStop 5 s + drain up to 20 s + 5 s fits the 30 s grace period.
            thread.join(timeout=5)
            # A quiet watch can block the thread. Release claims from here as well.
            watcher.release_claims()

    # No /docs or /openapi.json on the Ingress (only /jobs and /health are routed).
    # They stay available inside the cluster and through a port-forward.
    app = FastAPI(title="Job Management API", version="0.1.0", lifespan=lifespan)
    app.state.metrics = metrics
    app.state.service = service
    app.state.watcher = watcher
    app.state.watcher_thread = None
    app.state.watcher_required = run_watcher
    app.state.auth = auth

    # ------------------------------------------------------------------ middleware
    @app.middleware("http")
    async def observe(request: Request, call_next):
        client_id = request.headers.get("x-request-id", "")
        request_id = client_id if REQUEST_ID_RE.match(client_id) else uuid.uuid4().hex
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status = 500
        try:
            if await _body_too_large(request):
                response = error_response(
                    413, "payload_too_large", f"the body is larger than {MAX_BODY_BYTES} bytes"
                )
            else:
                response = await call_next(request)
            status = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            elapsed = time.perf_counter() - started
            route = request.scope.get("route")
            template = route.path if route is not None else "unmatched"
            metrics.request_duration.labels(request.method, template, str(status)).observe(elapsed)
            log.info(
                "request",
                extra={
                    "fields": {
                        "method": request.method,
                        "route": template,
                        "status": status,
                        "duration_ms": round(elapsed * 1000, 2),
                    }
                },
            )
            request_id_var.reset(token)

    # ------------------------------------------------------------------ auth
    def caller_for(verb: str):
        def dependency(request: Request) -> Caller:
            # Sync on purpose: the reviews are blocking calls, FastAPI runs this in a thread.
            return auth.authorize(request.headers.get("authorization"), verb)

        return Depends(dependency)

    @app.exception_handler(Unauthenticated)
    async def _unauthenticated(_: Request, exc: Unauthenticated):
        return error_response(
            401, "unauthenticated", str(exc), headers={"WWW-Authenticate": 'Bearer realm="job-api"'}
        )

    @app.exception_handler(Forbidden)
    async def _forbidden(_: Request, exc: Forbidden):
        return error_response(403, "forbidden", str(exc))

    # ------------------------------------------------------------------ error handlers
    @app.exception_handler(InvalidRequest)
    async def _invalid(_: Request, exc: InvalidRequest):
        return error_response(400, "invalid_request", str(exc))

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        metrics.submission_rejected.labels("invalid").inc()
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
        return error_response(
            400, "invalid_request", f"{where}: {first.get('msg', 'invalid request')}".strip(": ")
        )

    @app.exception_handler(NotFound)
    async def _not_found(_: Request, exc: NotFound):
        return error_response(404, "not_found", str(exc))

    @app.exception_handler(Conflict)
    async def _conflict(_: Request, exc: Conflict):
        return error_response(409, "conflict", str(exc))

    @app.exception_handler(QuotaExceeded)
    async def _quota(_: Request, exc: QuotaExceeded):
        return error_response(
            429,
            "quota_exceeded",
            "the namespace job quota is exhausted, retry later",
            headers={"Retry-After": QUOTA_RETRY_AFTER_SECONDS},
        )

    @app.exception_handler(Unavailable)
    async def _unavailable(_: Request, exc: Unavailable):
        return error_response(
            503,
            "unavailable",
            "the Kubernetes API is unavailable, retry later",
            headers={"Retry-After": RETRY_AFTER_SECONDS},
        )

    @app.exception_handler(JobError)
    async def _internal(_: Request, exc: JobError):
        log.error("job error", extra={"fields": {"error": str(exc)}})
        return error_response(500, "internal", "internal error")

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception):
        log.exception("unhandled error")
        return error_response(500, "internal", "internal error")

    # ------------------------------------------------------------------ routes
    @app.post("/jobs", status_code=201)
    def create_job(
        body: CreateJobRequest,
        response: Response,
        caller: Annotated[Caller, caller_for("create")],
    ):
        owner = None if caller.user == "anonymous" else caller.user
        info, created = service.create(body.name, body.command, owner)
        if created:
            response.headers["Location"] = f"/jobs/{info.name}"
        else:
            response.status_code = 200
        return info.to_dict()

    @app.get("/jobs")
    def list_jobs(_caller: Annotated[Caller, caller_for("list")]):
        return {"items": [info.to_dict() for info in service.list()]}

    @app.get("/jobs/{name}")
    def get_job(name: str, _caller: Annotated[Caller, caller_for("get")]):
        return service.get(name).to_dict()

    @app.delete("/jobs/{name}", status_code=204)
    def delete_job(name: str, _caller: Annotated[Caller, caller_for("delete")]):
        service.delete(name)
        return Response(status_code=204)

    # async: no blocking work. It runs on the event loop, not in the worker threads
    # that Kubernetes calls can fill. Probes stay fast during an API server hang.
    @app.get("/health")
    async def health():
        # Liveness and readiness (D19). This never calls the Kubernetes API.
        thread = app.state.watcher_thread
        if app.state.watcher_required and not (thread is not None and thread.is_alive()):
            return JSONResponse(status_code=503, content={"status": "watcher not running"})
        return {"status": "ok"}

    @app.get("/metrics")
    async def prometheus_metrics():
        return Response(content=metrics.render(), media_type=CONTENT_TYPE)

    return app
