import yaml
from helmutil import of_kind, one, render

STANDARD_LABELS = {
    "app.kubernetes.io/name": "job-api",
    "app.kubernetes.io/instance": "job-api",
    "app.kubernetes.io/managed-by": "Helm",
}


def test_every_object_has_the_standard_labels():
    objects = render()
    assert objects
    for obj in objects:
        labels = obj["metadata"]["labels"]
        for key, value in STANDARD_LABELS.items():
            assert labels[key] == value, f"{obj['kind']}/{obj['metadata']['name']} label {key}"
        assert labels["helm.sh/chart"].startswith("job-api-")


def test_every_object_lives_in_the_release_namespace():
    objects = render(namespace="team-a")
    for obj in objects:
        if obj["kind"] == "ClusterRoleBinding":  # cluster-scoped, see test_rbac.py
            continue
        assert obj["metadata"]["namespace"] == "team-a", obj["kind"]
    assert "namespace: jobs" not in yaml.safe_dump(objects)


def test_no_secret_is_rendered():
    assert of_kind(render(), "Secret") == []
    assert of_kind(render("s3.existingSecret=other-secret"), "Secret") == []


def test_fullname_follows_the_release_name():
    default = render()
    assert one(default, "ServiceAccount", "job-api")
    other = render(release="prod")
    assert one(other, "ServiceAccount", "prod-job-api")
    assert other[0]["metadata"]["labels"]["app.kubernetes.io/instance"] == "prod"


def test_api_service_account_keeps_its_token():
    sa = one(render(), "ServiceAccount", "job-api")
    assert sa.get("automountServiceAccountToken", True) is True


def test_job_runner_service_account_has_no_token():
    sa = one(render(), "ServiceAccount", "job-runner")
    assert sa["automountServiceAccountToken"] is False


def test_job_runner_name_follows_the_values():
    objects = render("job.serviceAccountName=runner-x")
    assert one(objects, "ServiceAccount", "runner-x")
    assert [
        o for o in of_kind(objects, "ServiceAccount") if o["metadata"]["name"] == "job-runner"
    ] == []
