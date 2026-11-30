"""Run scripts/e2e_observability.sh against fake Prometheus, Grafana and API servers.

The real script needs a cluster. Here `kubectl` is a stub and servers give canned answers.
Checks, retries and exit code run without a cluster.
"""

import base64
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
from helm_util import ROOT

SCRIPT = ROOT / "scripts" / "e2e_observability.sh"
RULES = ["JobApiDown", "JobSubmissionErrorsHigh", "JobFailureRateHigh", "JobApiLatencyHigh"]
RECORD = "job_api:latency_sli:ratio_rate5m"

FAKE_KUBECTL = """#!/usr/bin/env bash
case "$*" in
  *port-forward*) exec sleep 600 ;;
  *admin-user*) printf admin | base64 ;;
  *admin-password*) printf pw | base64 ;;
esac
"""


def healthy_state():
    return {
        "target_count": "2",
        "ratio": "0.97",
        "api_down_firing": False,
        "rules": [{"name": n, "health": "ok"} for n in [*RULES, RECORD]],
        "dashboards": [{"uid": "job-api", "title": "Job API"}],
        "datasource": True,
        "api_requests": [],
    }


def serve(handler_for_state, state):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for_state(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def reply(handler, body, code=200):
    data = json.dumps(body).encode()
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def prometheus(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/-/ready":
                return reply(self, {})
            if url.path == "/api/v1/rules":
                rules = state["rules"]
                return reply(self, {"data": {"groups": [{"name": "g", "rules": rules}]}})
            query = parse_qs(url.query).get("query", [""])[0]
            result = []
            if query.startswith("count(up{"):
                result = [{"value": [0, state["target_count"]]}]
            elif query.startswith(RECORD) and state["ratio"] is not None:
                result = [{"value": [0, state["ratio"]]}]
            elif query.startswith("count(ALERTS") and state["api_down_firing"]:
                result = [{"value": [0, "1"]}]
            return reply(self, {"data": {"result": result}})

    return Handler


def grafana(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/api/health":
                return reply(self, {"database": "ok"})
            wanted = "Basic " + base64.b64encode(b"admin:pw").decode()
            if self.headers.get("Authorization") != wanted:
                return reply(self, {"message": "unauthorized"}, 401)
            if path == "/api/search":
                return reply(self, state["dashboards"])
            if path == "/api/datasources/uid/prometheus" and state["datasource"]:
                return reply(self, {"uid": "prometheus"})
            return reply(self, {"message": "not found"}, 404)

    return Handler


def api(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            state["api_requests"].append(self.path)
            return reply(self, {"items": []})

    return Handler


@pytest.fixture
def cluster(tmp_path):
    state = healthy_state()
    servers = [serve(prometheus, state), serve(grafana, state), serve(api, state)]
    (tmp_path / "kubectl").write_text(FAKE_KUBECTL)
    (tmp_path / "kubectl").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "PROM_PORT": str(servers[0].server_port),
        "GRAFANA_PORT": str(servers[1].server_port),
        "API_BASE": f"http://127.0.0.1:{servers[2].server_port}",
        "WAIT_SECONDS": "1",
        "POLL_SECONDS": "0.2",
        "GRAFANA": "true",
    }
    yield state, env
    for server in servers:
        server.shutdown()


def run(env):
    return subprocess.run([str(SCRIPT)], env=env, capture_output=True, text=True, check=False)


def verdicts(result):
    """{check name: PASS or FAIL} from script output. SKIP lines are not checks."""
    lines = [line.split() for line in result.stdout.splitlines() if line[:4] in ("PASS", "FAIL")]
    return {words[1]: words[0] for words in lines}


def test_everything_healthy_passes_and_sends_traffic(cluster):
    state, env = cluster
    result = run(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert verdicts(result) == dict.fromkeys(
        [
            "prometheus_reachable",
            "target_up",
            "rules_loaded",
            "recording_rule_has_data",
            "api_down_not_firing",
            "grafana_reachable",
            "grafana_datasource_uid",
            "grafana_dashboard_loaded",
        ],
        "PASS",
    )
    assert "all observability checks passed" in result.stdout
    assert any(p == "/jobs/no-such-job" for p in state["api_requests"])


@pytest.mark.parametrize(
    ("change", "failing"),
    [
        ({"target_count": "1"}, "target_up"),
        ({"rules": [{"name": n, "health": "ok"} for n in RULES]}, "rules_loaded"),
        (
            {"rules": [{"name": n, "health": "err"} for n in [*RULES, RECORD]]},
            "rules_loaded",
        ),
        ({"ratio": None}, "recording_rule_has_data"),
        ({"api_down_firing": True}, "api_down_not_firing"),
        ({"dashboards": []}, "grafana_dashboard_loaded"),
        ({"datasource": False}, "grafana_datasource_uid"),
    ],
)
def test_each_broken_piece_fails_its_own_check_and_the_run(cluster, change, failing):
    state, env = cluster
    state.update(change)
    result = run(env)
    assert result.returncode == 1
    seen = verdicts(result)
    assert seen[failing] == "FAIL"
    assert [name for name, kind in seen.items() if kind == "FAIL"] == [failing]


def test_grafana_checks_are_skipped_when_grafana_is_off(cluster):
    state, env = cluster
    state["dashboards"] = []
    result = run({**env, "GRAFANA": "false"})
    assert result.returncode == 0
    assert "SKIP  grafana checks (GRAFANA=false)" in result.stdout
    assert not any(name.startswith("grafana") for name in verdicts(result))


def test_a_wrong_grafana_password_fails(cluster, tmp_path):
    _, env = cluster
    (tmp_path / "kubectl").write_text(FAKE_KUBECTL.replace("printf pw", "printf wrong"))
    result = run(env)
    assert result.returncode == 1
    assert verdicts(result)["grafana_dashboard_loaded"] == "FAIL"
