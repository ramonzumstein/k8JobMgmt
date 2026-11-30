#!/usr/bin/env python3
"""Print the base64 "user:secret" for a registry host from the Docker login.

Reads ~/.docker/config.json. Supports the inline auth field and credential helpers.
Usage: docker_auth.py <registry host>
"""

import base64
import json
import os
import subprocess
import sys


def docker_config() -> dict:
    path = os.path.join(
        os.environ.get("DOCKER_CONFIG", os.path.expanduser("~/.docker")), "config.json"
    )
    try:
        with open(path) as handle:
            return json.load(handle)
    except FileNotFoundError:
        return {}


def auth_for(host: str, config: dict, run=subprocess.run) -> str | None:
    inline = config.get("auths", {}).get(host, {}).get("auth")
    if inline:
        return inline
    helper = config.get("credHelpers", {}).get(host) or config.get("credsStore")
    if not helper:
        return None
    result = run([f"docker-credential-{helper}", "get"], input=host, capture_output=True, text=True)
    if result.returncode != 0:
        return None
    data = json.loads(result.stdout)
    pair = f"{data['Username']}:{data['Secret']}"
    return base64.b64encode(pair.encode()).decode()


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: docker_auth.py <registry host>", file=sys.stderr)
        return 2
    host = sys.argv[1]
    auth = auth_for(host, docker_config())
    if not auth:
        print(f"no Docker login for {host}. Run: docker login {host}", file=sys.stderr)
        return 1
    print(auth)
    return 0


if __name__ == "__main__":
    sys.exit(main())
