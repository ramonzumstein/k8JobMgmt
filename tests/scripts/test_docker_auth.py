"""Tests for environment/docker_auth.py (registry mirror login, D21)."""

import base64
import importlib.util
import json
import pathlib
import subprocess
import sys

SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "environment" / "docker_auth.py"
spec = importlib.util.spec_from_file_location("docker_auth", SCRIPT)
docker_auth = importlib.util.module_from_spec(spec)
spec.loader.exec_module(docker_auth)

HOST = "mirror.example.com"


def helper(stdout="", returncode=0):
    calls = []

    def run(cmd, input, capture_output, text):
        calls.append((cmd, input))
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr="")

    return run, calls


def test_inline_auth_is_returned_as_is():
    config = {"auths": {HOST: {"auth": "dXNlcjpzZWNyZXQ="}}}
    assert docker_auth.auth_for(HOST, config) == "dXNlcjpzZWNyZXQ="


def test_credential_helper_for_the_host_is_used():
    run, calls = helper(json.dumps({"Username": "user", "Secret": "secret"}))
    config = {"credHelpers": {HOST: "pass"}}
    auth = docker_auth.auth_for(HOST, config, run=run)
    assert base64.b64decode(auth).decode() == "user:secret"
    assert calls == [(["docker-credential-pass", "get"], HOST)]


def test_global_creds_store_is_the_fallback():
    run, calls = helper(json.dumps({"Username": "u", "Secret": "s"}))
    auth = docker_auth.auth_for(HOST, {"credsStore": "secretservice"}, run=run)
    assert base64.b64decode(auth).decode() == "u:s"
    assert calls[0][0] == ["docker-credential-secretservice", "get"]


def test_failing_helper_means_no_login():
    run, _ = helper(returncode=1)
    assert docker_auth.auth_for(HOST, {"credsStore": "desktop"}, run=run) is None


def test_no_login_for_the_host():
    assert docker_auth.auth_for(HOST, {"auths": {"other.example": {"auth": "x"}}}) is None


def test_cli_fails_with_a_login_hint(tmp_path):
    (tmp_path / "config.json").write_text("{}")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), HOST],
        capture_output=True,
        text=True,
        env={"DOCKER_CONFIG": str(tmp_path), "PATH": "/usr/bin:/bin"},
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert f"docker login {HOST}" in result.stderr


def test_cli_prints_the_auth(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"auths": {HOST: {"auth": "YWJjOmRlZg=="}}}))
    result = subprocess.run(
        [sys.executable, str(SCRIPT), HOST],
        capture_output=True,
        text=True,
        env={"DOCKER_CONFIG": str(tmp_path), "PATH": "/usr/bin:/bin"},
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "YWJjOmRlZg=="
