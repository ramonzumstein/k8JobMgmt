"""Render the chart with `helm template` and parse the output."""

import json
import pathlib
import shutil
import subprocess
import tempfile

import pytest
import yaml

CHART = pathlib.Path(__file__).resolve().parents[1] / "job-api"
HELM = shutil.which("helm")

_cache: dict = {}


class HelmError(Exception):
    """`helm template` exits with an error."""


def render(*sets, values=None, namespace="jobs", release="job-api"):
    """Render the chart. Return all objects as a list of dicts.

    sets: `--set key=value` arguments, for example "replicaCount=3".
    values: dict written to a values file, passed with `-f`.
    Results are cached. Tests must not modify them.
    """
    if HELM is None:
        pytest.skip("helm is not on PATH")
    key = (sets, json.dumps(values, sort_keys=True), namespace, release)
    if key in _cache:
        return _cache[key]
    cmd = [HELM, "template", release, str(CHART), "--namespace", namespace]
    for item in sets:
        cmd += ["--set", item]
    with tempfile.TemporaryDirectory() as tmp:
        if values is not None:
            path = pathlib.Path(tmp) / "values.yaml"
            path.write_text(yaml.safe_dump(values))
            cmd += ["-f", str(path)]
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
    if proc.returncode != 0:
        raise HelmError(proc.stderr.strip())
    objects = [doc for doc in yaml.safe_load_all(proc.stdout) if doc]
    _cache[key] = objects
    return objects


def of_kind(objects, kind):
    return [o for o in objects if o["kind"] == kind]


def one(objects, kind, name=None):
    """Return the single object of this kind (and name). Fail the test otherwise."""
    found = [o for o in of_kind(objects, kind) if name is None or o["metadata"]["name"] == name]
    assert len(found) == 1, f"expected one {kind} {name or ''}, found {len(found)}"
    return found[0]


def api_container(objects):
    deployment = one(objects, "Deployment", "job-api")
    return deployment["spec"]["template"]["spec"]["containers"][0]


def pod_spec(objects):
    return one(objects, "Deployment", "job-api")["spec"]["template"]["spec"]


def notes(*sets, namespace="jobs", release="job-api"):
    """Return the NOTES text of `helm install` (client-side dry run, no cluster)."""
    if HELM is None:
        pytest.skip("helm is not on PATH")
    cmd = [HELM, "install", release, str(CHART), "--namespace", namespace, "--dry-run=client"]
    for item in sets:
        cmd += ["--set", item]
    proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
    if proc.returncode != 0:
        raise HelmError(proc.stderr.strip())
    return proc.stdout.split("NOTES:\n", 1)[1]
