"""The repository version lives in VERSION. Every place that states a version must match it."""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
VERSION = (ROOT / "VERSION").read_text().strip()


def read(path: str) -> str:
    return (ROOT / path).read_text()


def test_version_file_is_semver():
    assert re.fullmatch(r"\d+\.\d+\.\d+", VERSION)


def test_python_packages_use_the_repository_version():
    for path in ("application/pyproject.toml", "cli/pyproject.toml"):
        assert re.search(rf'^version = "{re.escape(VERSION)}"$', read(path), re.M), path


def test_chart_and_app_version_use_the_repository_version():
    chart = read("helm/job-api/Chart.yaml")
    assert re.search(rf"^version: {re.escape(VERSION)}$", chart, re.M)
    assert re.search(rf'^appVersion: "{re.escape(VERSION)}"$', chart, re.M)


def test_the_api_reports_the_repository_version():
    assert f'version="{VERSION}"' in read("application/src/jobapi/app.py")
