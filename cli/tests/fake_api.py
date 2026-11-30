"""Fake job API for the write commands of kjob. Same status codes and bodies as the real API.

It acts on the same fake cluster as the read commands, so a test can create with the API
and inspect with the Kubernetes client.
"""

import json

from jobcore.config import JobDefaults
from jobcore.constants import ANN_REQUEST_HASH
from jobcore.errors import AlreadyExists, InvalidRequest, NotFound
from jobcore.spec import build_job, request_hash
from jobcore.status import to_info
from jobcore.testing import TEST_TOKEN, TEST_USER

from kjob.api import Response


def _error(status, code, message, headers=None):
    return Response(status, headers or {}, {"error": {"code": code, "message": message}})


class FakeJobApi:
    def __init__(self, k8s) -> None:
        self.k8s = k8s
        self.tokens = {TEST_TOKEN: TEST_USER}
        self.requests: list[tuple[str, str, dict]] = []
        self.fail_statuses: list[int] = []  # Answer these statuses first, one per request.
        self.unreachable = 0  # Raise a connection error for this many requests.
        self.forbidden = False

    def __call__(self, method, url, headers, body):
        self.requests.append((method, url, headers))
        if self.unreachable:
            self.unreachable -= 1
            raise ConnectionRefusedError("[Errno 111] Connection refused")
        if self.fail_statuses:
            status = self.fail_statuses.pop(0)
            return _error(status, "unavailable", "the Kubernetes API is unavailable, retry later",
                          {"Retry-After": "1"})  # fmt: skip
        user = self.tokens.get(headers.get("Authorization", "").removeprefix("Bearer "))
        if user is None:
            return _error(401, "unauthenticated", "a bearer token is required")
        if self.forbidden:
            verb = "create" if method == "POST" else "delete"
            return _error(403, "forbidden", f"{user} may not {verb} jobs.jobplatform.io")
        path = url.split("://", 1)[1].split("/", 1)[1]
        if method == "POST" and path == "jobs":
            return self._create(json.loads(body), user)
        if method == "DELETE" and path.startswith("jobs/"):
            return self._delete(path.removeprefix("jobs/"))
        return _error(404, "not_found", "Not Found")

    def _create(self, payload, user):
        name, command = payload["name"], payload["command"]
        try:
            job = build_job(name, command, JobDefaults(namespace=self.k8s.namespace), user)
        except InvalidRequest as exc:
            return _error(400, "invalid_request", str(exc))
        try:
            created = self.k8s.create_job(job)
        except AlreadyExists:
            try:
                existing = self.k8s.get_job(name)
            except NotFound:
                return _error(
                    409, "conflict", f"name {name} is in use by a job this API does not manage"
                )
            if (existing.metadata.annotations or {}).get(ANN_REQUEST_HASH) == request_hash(command):
                return Response(200, {}, to_info(existing).to_dict())
            return _error(409, "conflict", f"job {name} already exists with a different command")
        return Response(201, {"Location": f"/jobs/{name}"}, to_info(created).to_dict())

    def _delete(self, name):
        try:
            self.k8s.delete_job(name)
        except NotFound:
            return _error(404, "not_found", f"job {name} not found")
        return Response(204, {}, {})
