"""HTTP client for the job API. Standard library only.

It connects to an address and sends a Host header. The Ingress routes by host,
so no DNS entry is needed: 127.0.0.1:80 plus Host: jobs.localtest.me works.
"""

import http.client
import json
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit


@dataclass
class Result:
    method: str
    path: str
    status: int  # 0 means no HTTP answer (connection error or timeout)
    seconds: float
    started: float  # wall clock at send, for fault windows
    phase: str = ""
    body: dict | list | None = None
    headers: dict = field(default_factory=dict)  # lower-case names
    error: str | None = None
    job: str | None = None  # job name the request is about, if any


class ApiClient:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:80",
        host: str | None = "jobs.localtest.me",
        timeout: float = 10.0,
        token: str | None = None,
    ) -> None:
        parts = urlsplit(base_url)
        self.hostname = parts.hostname or "127.0.0.1"
        self.port = parts.port or 80
        self.host_header = host
        self.timeout = timeout
        self.token = token  # sent as a bearer token on every request (D23)
        self.results: list[Result] = []
        self._lock = threading.Lock()

    def request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        phase: str = "",
        job: str | None = None,
        record: bool = True,
    ) -> Result:
        payload = json.dumps(body).encode() if body is not None else None
        headers = {"Accept": "application/json"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if self.host_header:
            headers["Host"] = self.host_header
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        started = time.time()
        t0 = time.perf_counter()
        status, data, resp_headers, error = 0, None, {}, None
        # One connection per request. Pooled connections hide failed replicas.
        conn = http.client.HTTPConnection(self.hostname, self.port, timeout=self.timeout)
        try:
            conn.request(method, path, body=payload, headers=headers)
            response = conn.getresponse()
            raw = response.read()
            status = response.status
            resp_headers = {k.lower(): v for k, v in response.getheaders()}
            if raw and "json" in resp_headers.get("content-type", ""):
                data = json.loads(raw)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            status, error = 0, f"{type(exc).__name__}: {exc}"
        finally:
            conn.close()
        result = Result(
            method=method,
            path=path,
            status=status,
            seconds=time.perf_counter() - t0,
            started=started,
            phase=phase,
            body=data,
            headers=resp_headers,
            error=error,
            job=job,
        )
        if record:
            with self._lock:
                self.results.append(result)
        return result

    # ------------------------------------------------------------------ endpoints
    def create_job(self, name: str, command: str, phase: str = "load") -> Result:
        return self.request(
            "POST", "/jobs", {"name": name, "command": command}, phase=phase, job=name
        )

    def get_job(self, name: str, phase: str = "poll") -> Result:
        return self.request("GET", f"/jobs/{name}", phase=phase, job=name)

    def list_jobs(self, phase: str = "poll") -> Result:
        return self.request("GET", "/jobs", phase=phase)

    def delete_job(self, name: str, phase: str = "cleanup") -> Result:
        return self.request("DELETE", f"/jobs/{name}", phase=phase, job=name)

    def health(self, phase: str = "health") -> Result:
        return self.request("GET", "/health", phase=phase)

    def metrics_text(self) -> str | None:
        """Metrics of one replica, chosen by the Service. Not recorded."""
        conn = http.client.HTTPConnection(self.hostname, self.port, timeout=self.timeout)
        try:
            headers = {"Host": self.host_header} if self.host_header else {}
            conn.request("GET", "/metrics", headers=headers)
            response = conn.getresponse()
            text = response.read().decode()
            return text if response.status == 200 else None
        except (OSError, http.client.HTTPException):
            return None
        finally:
            conn.close()

    # ------------------------------------------------------------------ statistics
    def snapshot(self) -> list[Result]:
        with self._lock:
            return list(self.results)


def status_counts(results: list[Result]) -> dict[str, int]:
    """Count by status. Key "0" is a request without an HTTP answer."""
    counts: dict[str, int] = {}
    for result in results:
        key = str(result.status)
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))
