"""Test helpers: render the chart with helm, load scripts by path."""

import importlib.util
import shutil
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "helm" / "job-api"


def load_script(name):
    """Import scripts/<name>.py. No scripts package needed."""
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def render_text(*helm_args, release="job-api", namespace="jobs"):
    """Run `helm template`. Return manifests as text."""
    helm = shutil.which("helm")
    assert helm, "helm is not on PATH"
    result = subprocess.run(
        [helm, "template", release, str(CHART), "--namespace", namespace, *helm_args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def render(*helm_args, release="job-api", namespace="jobs"):
    """Run `helm template`. Return all objects as dicts."""
    text = render_text(*helm_args, release=release, namespace=namespace)
    return [doc for doc in yaml.safe_load_all(text) if doc]


def of_kind(docs, kind):
    return [doc for doc in docs if doc["kind"] == kind]


def service(docs):
    (svc,) = of_kind(docs, "Service")
    return svc
