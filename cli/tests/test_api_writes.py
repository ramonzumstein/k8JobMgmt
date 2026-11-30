"""create and delete through the job API (D24): retries, tokens and errors. And kjob login."""

import os
import stat

import pytest

from kjob.api import ATTEMPTS, JobApi, Response


def test_a_transient_503_is_retried_with_retry_after_and_then_succeeds(cluster):
    cluster.api.fail_statuses = [503, 502]
    result = cluster.run("create", "test-job", "-c", "sleep 60")
    assert result.exit_code == 0
    assert result.stdout == "Job test-job created\n"
    assert cluster.sleeps == [1.0, 1.0]  # Retry-After: 1 from the fake
    assert list(cluster.batch.jobs) == ["test-job"]


def test_connection_errors_are_retried_then_reported_in_one_line(cluster):
    cluster.api.unreachable = ATTEMPTS
    result = cluster.run("create", "test-job", "-c", "sleep 60")
    assert result.exit_code == 1
    assert result.stderr.startswith(
        "Error: job API unavailable: cannot reach http://jobs.localtest"
    )
    assert len(result.stderr.splitlines()) == 1
    assert cluster.sleeps == [0.5, 1.0, 2.0]


def test_a_retry_after_a_lost_answer_is_reported_as_unchanged(cluster):
    cluster.run("create", "test-job", "-c", "sleep 60")
    result = cluster.run("create", "test-job", "-c", "sleep 60")
    assert result.stdout == "Job test-job already exists, unchanged\n"


def test_a_missing_or_wrong_token_explains_how_to_log_in(cluster):
    cluster.state.token = "wrong"
    result = cluster.run("create", "test-job", "-c", "sleep 60")
    assert result.exit_code == 1
    assert result.stderr == (
        "Error: authentication failed: a bearer token is required. "
        "Run `kjob login` or set KJOB_TOKEN\n"
    )
    assert cluster.batch.jobs == {}


def test_a_forbidden_user_gets_one_line(cluster):
    cluster.api.forbidden = True
    result = cluster.run("delete", "job-123")
    assert result.exit_code == 1
    assert result.stderr.startswith("Error: not allowed: system:serviceaccount:")


def test_the_server_option_and_environment_variable_set_the_url(cluster):
    cluster.run("--server", "http://127.0.0.1:8080/", "create", "a", "-c", "true")
    cluster.run("create", "b", "-c", "true", env={"KJOB_SERVER": "http://api.test"})
    urls = [url for _, url, _ in cluster.api.requests]
    assert urls[0] == "http://127.0.0.1:8080/jobs"
    assert urls[1] == "http://api.test/jobs"


def test_kjob_token_beats_the_token_file(cluster, tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("from-file\n")
    cluster.state.token = None
    cluster.api.tokens["from-file"] = "file-user"
    cluster.api.tokens["from-env"] = "env-user"
    env = {"KJOB_TOKEN_FILE": str(token_file)}
    cluster.run("create", "a", "-c", "true", env=env)
    cluster.run("create", "b", "-c", "true", env={**env, "KJOB_TOKEN": "from-env"})
    assert [h["Authorization"] for _, _, h in cluster.api.requests] == [
        "Bearer from-file",
        "Bearer from-env",
    ]


def test_the_kubeconfig_token_is_never_sent_without_opt_in(cluster, tmp_path):
    cluster.state.token = None
    cluster.state.kubeconfig_token = lambda context: "kube-admin-token"
    result = cluster.run("create", "a", "-c", "true", env={"KJOB_TOKEN_FILE": str(tmp_path / "x")})
    assert result.exit_code == 1
    assert "Authorization" not in cluster.api.requests[0][2]


def test_the_kubeconfig_token_is_used_with_opt_in(cluster, tmp_path):
    cluster.state.token = None
    cluster.state.kubeconfig_token = lambda context: "kube-sso-token"
    cluster.api.tokens["kube-sso-token"] = "oidc:alice"
    env = {"KJOB_TOKEN_FILE": str(tmp_path / "x"), "KJOB_USE_KUBECONFIG_TOKEN": "1"}
    result = cluster.run("create", "a", "-c", "true", env=env)
    assert result.exit_code == 0
    assert cluster.api.requests[0][2]["Authorization"] == "Bearer kube-sso-token"


def test_redirects_are_not_followed():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from kjob.api import urllib_transport

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(307)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/jobs"
    reply = urllib_transport("POST", url, {"Authorization": "Bearer secret"}, b"{}")
    server.server_close()
    assert reply.status == 307
    assert seen == [("/jobs", "Bearer secret")]  # one request, nothing sent to /elsewhere


def test_local_validation_answers_without_a_request(cluster):
    result = cluster.run("create", "Bad_Name", "-c", "true")
    assert result.exit_code == 1
    assert cluster.api.requests == []


def test_login_requests_an_audience_bound_token_and_stores_it_privately(cluster, tmp_path):
    path = tmp_path / "kjob" / "token"
    result = cluster.run("login", "--user", "alice", env={"KJOB_TOKEN_FILE": str(path)})
    assert result.exit_code == 0, result.stderr
    assert cluster.core.token_requests == [("alice", "jobplatform-users", ["job-api"])]
    assert result.stdout.startswith("Logged in as system:serviceaccount:jobplatform-users:alice")
    assert path.read_text().strip().startswith("token-jobplatform-users-alice-")
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_create_after_login_uses_the_stored_token(cluster, tmp_path):
    env = {"KJOB_TOKEN_FILE": str(tmp_path / "token")}
    cluster.state.token = None
    cluster.run("login", env=env)
    token = (tmp_path / "token").read_text().strip()
    cluster.api.tokens[token] = "system:serviceaccount:jobplatform-users:demo"
    result = cluster.run("create", "test-job", "-c", "true", env=env)
    assert result.exit_code == 0
    assert (
        cluster.batch.jobs["test-job"]
        .metadata.annotations["jobplatform.io/owner"]
        .endswith(":demo")
    )


@pytest.mark.parametrize("value", ["2", "abc"])
def test_retry_after_is_capped_and_parsed_safely(value):
    sleeps = []
    replies = [Response(503, {"Retry-After": value}, {}), Response(201, {}, {"name": "a"})]
    api = JobApi("http://x", "t", transport=lambda *a: replies.pop(0), sleep=sleeps.append)
    assert api.create("a", "true") == ({"name": "a"}, True)
    assert sleeps == ([2.0] if value == "2" else [0.5])
