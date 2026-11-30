import json
import logging

import pytest

from jobapi.config import ConfigError, Settings
from jobapi.logging_setup import JsonFormatter, request_id_var
from jobapi.s3 import ArtifactStore, UploadError

ENV = {
    "JOB_NAMESPACE": "jobs",
    "S3_ENDPOINT": "http://seaweedfs:8333",
    "S3_BUCKET": "job-artifacts",
    "S3_ACCESS_KEY": "ak",
    "S3_SECRET_KEY": "sk",
}


def test_artifact_is_stored_as_json_under_the_deterministic_key(s3):
    store, client = s3
    key = store.put_result("test-job", "uid-1", {"name": "test-job", "status": "Completed"})
    assert key == "test-job/uid-1/result.json"
    obj = client.get_object(Bucket="job-artifacts", Key=key)
    assert obj["ContentType"] == "application/json"
    assert json.loads(obj["Body"].read()) == {"name": "test-job", "status": "Completed"}


def test_uploading_twice_overwrites_the_same_object(s3):
    store, client = s3
    store.put_result("j", "u", {"v": 1})
    store.put_result("j", "u", {"v": 2})
    listing = client.list_objects_v2(Bucket="job-artifacts")
    assert listing["KeyCount"] == 1
    assert json.loads(
        client.get_object(Bucket="job-artifacts", Key="j/u/result.json")["Body"].read()
    ) == {"v": 2}


def test_upload_failure_raises_upload_error(s3):
    _, client = s3
    with pytest.raises(UploadError):
        ArtifactStore(client, "bucket-that-does-not-exist").put_result("j", "u", {})


def test_settings_from_env_with_defaults():
    s = Settings.from_env(ENV)
    assert s.namespace == "jobs" and s.s3_bucket == "job-artifacts"
    assert s.job_ttl_seconds == 3600 and s.job_active_deadline_seconds == 3600
    assert s.claim_timeout_seconds == 120 and s.pod_name == "local"


def test_settings_overrides():
    s = Settings.from_env(
        {**ENV, "JOB_TTL_SECONDS": "60", "POD_NAME": "api-1", "JOB_IMAGE": "alpine:3"}
    )
    assert s.job_ttl_seconds == 60 and s.pod_name == "api-1" and s.job_image == "alpine:3"


@pytest.mark.parametrize("missing", list(ENV))
def test_missing_required_settings_fail_fast(missing):
    env = {k: v for k, v in ENV.items() if k != missing}
    with pytest.raises(ConfigError, match=missing):
        Settings.from_env(env)


def test_json_formatter_includes_request_id_and_fields():
    token = request_id_var.set("rid-9")
    try:
        record = logging.LogRecord("x", logging.WARNING, __file__, 1, "hello %s", ("world",), None)
        record.fields = {"job": "j1"}
        line = json.loads(JsonFormatter().format(record))
    finally:
        request_id_var.reset(token)
    assert line["message"] == "hello world" and line["request_id"] == "rid-9"
    assert line["job"] == "j1" and line["level"] == "WARNING" and line["ts"].endswith("Z")
