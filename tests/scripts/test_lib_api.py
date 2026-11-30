import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from lib.api import ApiClient, status_counts


class Handler(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *args):
        pass

    def _send(self, status, body=None, headers=None):
        raw = json.dumps(body).encode() if body is not None else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length))
        Handler.seen.append((self.path, self.headers.get("Host"), payload))
        if payload["name"] == "slow":
            time.sleep(0.2)
        if payload["name"] == "down":
            return self._send(503, {"error": {"code": "unavailable"}}, {"Retry-After": "5"})
        self._send(201, {"name": payload["name"], "uid": "u1"})

    def do_GET(self):
        if self.path == "/metrics":
            raw = b"jobs_completed_total 3.0\n"
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        self._send(200, {"status": "ok"})


@pytest.fixture
def server():
    Handler.seen = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def test_create_sends_the_host_header_and_parses_json(server):
    client = ApiClient(server, host="jobs.localtest.me")
    result = client.create_job("a", "sleep 1")
    assert result.status == 201
    assert result.body == {"name": "a", "uid": "u1"}
    assert Handler.seen == [("/jobs", "jobs.localtest.me", {"name": "a", "command": "sleep 1"})]


def test_latency_is_captured(server):
    client = ApiClient(server)
    slow = client.create_job("slow", "x")
    fast = client.create_job("fast", "x")
    assert slow.seconds >= 0.2
    assert fast.seconds < slow.seconds


def test_error_status_and_retry_after_are_kept(server):
    result = ApiClient(server).create_job("down", "x")
    assert result.status == 503
    assert result.headers["retry-after"] == "5"
    assert result.body["error"]["code"] == "unavailable"


def test_connection_error_gives_status_zero():
    client = ApiClient("http://127.0.0.1:1", timeout=1)
    result = client.health()
    assert result.status == 0
    assert result.error and "ConnectionRefusedError" in result.error


def test_results_are_recorded_with_phase_and_counted(server):
    client = ApiClient(server)
    client.create_job("a", "x", phase="load")
    client.create_job("down", "x", phase="load")
    client.health()
    client.request("GET", "/health", record=False)
    results = client.snapshot()
    assert [r.phase for r in results] == ["load", "load", "health"]
    assert status_counts(results) == {"200": 1, "201": 1, "503": 1}


def test_requests_from_many_threads_are_all_recorded(server):
    client = ApiClient(server)
    threads = [threading.Thread(target=client.health) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(client.snapshot()) == 20


def test_metrics_text_returns_the_body_or_none(server):
    assert ApiClient(server).metrics_text() == "jobs_completed_total 3.0\n"
    assert ApiClient("http://127.0.0.1:1", timeout=1).metrics_text() is None
