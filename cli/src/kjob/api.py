"""HTTP client for the write commands of kjob (D24). Standard library only.

`kjob create` and `kjob delete` go through the job API, so every write gets the API's
validation, chart settings, counters and authorization. Read commands stay direct.
"""

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote

from jobcore.errors import JobError

RETRY_STATUSES = {502, 503, 504}
ATTEMPTS = 4
FIRST_DELAY = 0.5
MAX_DELAY = 5.0
TIMEOUT_SECONDS = 15.0


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str]
    body: dict


# (method, url, headers, body bytes or None) -> Response. Tests replace it.
Transport = Callable[[str, str, dict[str, str], bytes | None], Response]


class ApiError(JobError):
    """The API answered with an error. `status` is the HTTP status, 0 if unreachable."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects. A redirect would carry the token to another address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def urllib_transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as reply:
            return Response(reply.status, dict(reply.headers), _json(reply.read()))
    except urllib.error.HTTPError as exc:
        return Response(exc.code, dict(exc.headers or {}), _json(exc.read()))


def _json(raw: bytes) -> dict:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


class JobApi:
    def __init__(
        self,
        base_url: str,
        token: str | None,
        transport: Transport = urllib_transport,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._token = token
        self._transport = transport
        self._sleep = sleep

    def _request(self, method: str, path: str, payload: dict | None = None) -> Response:
        """Send with retries on 502, 503, 504 and connection errors.

        Retrying POST is safe: the API is idempotent for the same name and command.
        Retrying DELETE is safe: a second delete of a gone Job is a 404, reported as such.
        """
        headers = {"Accept": "application/json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        body = None
        if payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        delay = FIRST_DELAY
        for attempt in range(1, ATTEMPTS + 1):
            try:
                reply = self._transport(method, self._base + path, headers, body)
            except OSError as exc:  # refused, DNS, timeout (URLError is an OSError)
                if attempt == ATTEMPTS:
                    raise ApiError(0, "unreachable", f"cannot reach {self._base}: {exc}") from exc
            else:
                if reply.status not in RETRY_STATUSES or attempt == ATTEMPTS:
                    return reply
                delay = _retry_after(reply, delay)
            self._sleep(delay)
            delay = min(delay * 2, MAX_DELAY)
        raise AssertionError("unreachable")  # pragma: no cover

    def create(self, name: str, command: str) -> tuple[dict, bool]:
        """Return (job, created). created is False when the API reports a retry (200)."""
        reply = self._request("POST", "/jobs", {"name": name, "command": command})
        if reply.status in (200, 201):
            return reply.body, reply.status == 201
        raise _error(reply)

    def delete(self, name: str) -> None:
        reply = self._request("DELETE", f"/jobs/{quote(name, safe='')}")
        if reply.status != 204:
            raise _error(reply)


def _retry_after(reply: Response, default: float) -> float:
    value = {k.lower(): v for k, v in reply.headers.items()}.get("retry-after")
    try:
        return min(float(value), MAX_DELAY) if value is not None else default
    except ValueError:
        return default


def _error(reply: Response) -> ApiError:
    error = reply.body.get("error") if isinstance(reply.body.get("error"), dict) else {}
    code = error.get("code", "http_error")
    message = error.get("message") or f"the API answered HTTP {reply.status}"
    return ApiError(reply.status, code, message)
