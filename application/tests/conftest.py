import boto3
import pytest
from moto import mock_aws

from jobapi.config import Settings
from jobapi.metrics import Metrics
from jobapi.s3 import ArtifactStore, UploadError
from jobcore.config import JobDefaults
from jobcore.testing import fake_k8s


@pytest.fixture
def defaults() -> JobDefaults:
    return JobDefaults(namespace="jobs")


@pytest.fixture
def k8s():
    """Return (K8sJobs, FakeBatchApi, FakeCoreApi) with in-memory fakes."""
    return fake_k8s("jobs")


@pytest.fixture
def settings() -> Settings:
    return Settings(
        namespace="jobs",
        s3_endpoint="http://seaweedfs:8333",
        s3_bucket="job-artifacts",
        s3_access_key="test",
        s3_secret_key="test",
        pod_name="pod-a",
        resync_seconds=1,
    )


@pytest.fixture
def metrics(k8s) -> Metrics:
    return Metrics(k8s_reachable=lambda: k8s[0].reachable)


class FakeStore:
    """Record uploads. Set fail to raise UploadError. Set before_put to run code before a store."""

    def __init__(self) -> None:
        self.objects: dict[str, dict] = {}
        self.fail = False
        self.before_put = None
        self.puts = 0

    def put_result(self, name, uid, payload):
        if self.before_put:
            self.before_put(name, uid)
        if self.fail:
            raise UploadError("simulated outage")
        self.puts += 1
        key = f"{name}/{uid}/result.json"
        self.objects[key] = payload
        return key


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


@pytest.fixture
def s3():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket="job-artifacts")
        yield ArtifactStore(client, "job-artifacts"), client
