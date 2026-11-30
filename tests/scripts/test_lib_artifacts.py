import json

import boto3
from lib.artifacts import Boto3Artifacts, cluster_artifacts
from moto import mock_aws


def seeded_bucket():
    client = boto3.client("s3", region_name="us-east-1")
    client.create_bucket(Bucket="job-artifacts")
    for i in range(1001):  # more than one list page (1000 keys)
        client.put_object(Bucket="job-artifacts", Key=f"bulk-{i}/u/result.json", Body=b"{}")
    client.put_object(
        Bucket="job-artifacts", Key="a/uid1/result.json", Body=json.dumps({"name": "a"}).encode()
    )


@mock_aws
def test_list_keys_pages_filters_by_prefix_and_get_json_parses(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "k")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "s")
    seeded_bucket()
    source = Boto3Artifacts(None, "k", "s")
    assert source.list_keys("a/") == ["a/uid1/result.json"]
    assert len(source.list_keys()) == 1002
    assert source.get_json("a/uid1/result.json") == {"name": "a"}


class StubKube:
    def __init__(self):
        self.forwarded = []
        self.secrets = []

    def secret_value(self, secret, key, namespace=None):
        self.secrets.append((namespace, secret))
        return {"accessKey": "AK", "secretKey": "SK"}[key]

    def port_forward(self, service, remote_port, local_port=0, wait=20.0, namespace=None):
        import contextlib

        @contextlib.contextmanager
        def forward():
            self.forwarded.append((namespace, service, remote_port))
            yield 45678

        return forward()


def test_cluster_artifacts_reads_the_secret_and_forwards_the_port():
    kube = StubKube()
    with cluster_artifacts(kube) as source:
        assert isinstance(source, Boto3Artifacts)
        assert source._client.meta.endpoint_url == "http://127.0.0.1:45678"
    assert kube.forwarded == [("storage", "seaweedfs", 8333)]
    # The reader identity of the storage namespace, never the API's write-only identity.
    assert set(kube.secrets) == {("storage", "s3-reader-credentials")}


@mock_aws
def test_missing_bucket_and_missing_key_raise_artifact_error(monkeypatch):
    import pytest
    from lib.artifacts import ArtifactError

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "k")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "s")
    source = Boto3Artifacts(None, "k", "s")
    with pytest.raises(ArtifactError):
        source.list_keys("a/")
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="job-artifacts")
    with pytest.raises(ArtifactError):
        source.get_json("nope/uid/result.json")
