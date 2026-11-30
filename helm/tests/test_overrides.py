from helmutil import api_container, of_kind, one, pod_spec, render

DEFAULT_OBJECTS = {
    ("ConfigMap", "job-api"),
    ("Deployment", "job-api"),
    ("Ingress", "job-api"),
    ("NetworkPolicy", "job-api"),
    ("PodDisruptionBudget", "job-api"),
    ("ResourceQuota", "job-api"),
    ("Role", "job-api"),
    ("RoleBinding", "job-api"),
    # Authentication (D23): users' roles and the API's auth-delegator binding.
    ("Role", "jobplatform-submitter"),
    ("Role", "jobplatform-viewer"),
    ("RoleBinding", "jobplatform-submitter"),
    ("RoleBinding", "jobplatform-viewer"),
    ("ClusterRoleBinding", "jobs-job-api-auth-delegator"),
    ("Service", "job-api"),
    ("ServiceAccount", "job-api"),
    ("ServiceAccount", "job-runner"),
    # Observability objects.
    ("ServiceMonitor", "job-api"),
    ("PrometheusRule", "job-api"),
    ("ConfigMap", "job-api-dashboard"),
}


def names(objects):
    return {(o["kind"], o["metadata"]["name"]) for o in objects}


def test_default_object_set():
    assert names(render()) == DEFAULT_OBJECTS


def test_optional_objects_can_all_be_switched_off():
    objects = render(
        "ingress.enabled=false",
        "podDisruptionBudget.enabled=false",
        "networkPolicy.enabled=false",
        "resourceQuota.enabled=false",
        "serviceMonitor.enabled=false",
        "prometheusRule.enabled=false",
        "dashboard.enabled=false",
        "auth.enabled=false",
    )
    assert names(objects) == DEFAULT_OBJECTS - {
        ("Role", "jobplatform-submitter"),
        ("Role", "jobplatform-viewer"),
        ("RoleBinding", "jobplatform-submitter"),
        ("RoleBinding", "jobplatform-viewer"),
        ("ClusterRoleBinding", "jobs-job-api-auth-delegator"),
        ("Ingress", "job-api"),
        ("PodDisruptionBudget", "job-api"),
        ("NetworkPolicy", "job-api"),
        ("ResourceQuota", "job-api"),
        ("ServiceMonitor", "job-api"),
        ("PrometheusRule", "job-api"),
        ("ConfigMap", "job-api-dashboard"),
    }


def test_image_and_replicas_are_honoured():
    objects = render(
        "image.repository=registry.test/team/api",
        "image.tag=v9",
        "image.pullPolicy=Always",
        "replicaCount=5",
    )
    assert api_container(objects)["image"] == "registry.test/team/api:v9"
    assert api_container(objects)["imagePullPolicy"] == "Always"
    assert one(objects, "Deployment")["spec"]["replicas"] == 5


def test_an_all_digit_tag_set_as_a_string_is_honoured():
    objects = render(values={"image": {"tag": "123456789012"}})
    assert api_container(objects)["image"] == "job-api:123456789012"


def test_resources_are_honoured():
    values = {
        "resources": {
            "requests": {"cpu": "250m", "memory": "256Mi"},
            "limits": {"cpu": "1", "memory": "512Mi"},
        }
    }
    assert api_container(render(values=values))["resources"] == values["resources"]


def test_s3_settings_are_honoured():
    objects = render(
        "s3.endpoint=https://s3.example.test:9000",
        "s3.bucket=other-artifacts",
        "s3.region=eu-west-1",
        "s3.existingSecret=other-secret",
    )
    data = one(objects, "ConfigMap", "job-api")["data"]
    assert data["S3_ENDPOINT"] == "https://s3.example.test:9000"
    assert data["S3_BUCKET"] == "other-artifacts"
    assert data["S3_REGION"] == "eu-west-1"
    env = {e["name"]: e for e in api_container(objects)["env"]}
    assert env["S3_ACCESS_KEY"]["valueFrom"]["secretKeyRef"]["name"] == "other-secret"


def test_job_and_tuning_settings_are_honoured():
    objects = render(
        "job.image=alpine:3.22",
        "job.ttlSecondsAfterFinished=7200",
        "job.backoffLimit=2",
        "job.activeDeadlineSeconds=600",
        "job.serviceAccountName=runner-x",
        "claimTimeoutSeconds=60",
        "resyncSeconds=10",
        "logLevel=DEBUG",
        "job.resources.requests.cpu=100m",
        "job.resources.requests.memory=64Mi",
        "job.resources.limits.cpu=1",
        "job.resources.limits.memory=512Mi",
        "job.tmpSizeLimit=128Mi",
        "auth.enabled=false",
        "auth.audience=other-api",
        "auth.cacheSeconds=5",
    )
    assert one(objects, "ConfigMap", "job-api")["data"] == {
        "S3_ENDPOINT": "http://seaweedfs.storage.svc.cluster.local:8333",
        "S3_BUCKET": "job-artifacts",
        "S3_REGION": "us-east-1",
        "JOB_IMAGE": "alpine:3.22",
        "JOB_TTL_SECONDS": "7200",
        "JOB_BACKOFF_LIMIT": "2",
        "JOB_ACTIVE_DEADLINE_SECONDS": "600",
        "JOB_SERVICE_ACCOUNT": "runner-x",
        "JOB_CPU_REQUEST": "100m",
        "JOB_MEMORY_REQUEST": "64Mi",
        "JOB_CPU_LIMIT": "1",
        "JOB_MEMORY_LIMIT": "512Mi",
        "JOB_TMP_SIZE_LIMIT": "128Mi",
        "CLAIM_TIMEOUT_SECONDS": "60",
        "RESYNC_SECONDS": "10",
        "LOG_LEVEL": "DEBUG",
        "AUTH_ENABLED": "false",
        "AUTH_AUDIENCE": "other-api",
        "AUTH_CACHE_SECONDS": "5",
    }


def test_a_custom_namespace_reaches_every_object_and_the_role_binding_subject():
    objects = render(namespace="team-b")
    namespaced = [o for o in objects if o["kind"] != "ClusterRoleBinding"]
    assert {o["metadata"]["namespace"] for o in namespaced} == {"team-b"}
    binding = one(objects, "RoleBinding", "job-api")
    assert binding["subjects"][0]["namespace"] == "team-b"
    assert "team-b" in str(one(objects, "NetworkPolicy")["spec"]["egress"])
    assert of_kind(objects, "ClusterRole") == []
    (delegator,) = of_kind(objects, "ClusterRoleBinding")
    assert delegator["metadata"]["name"] == "team-b-job-api-auth-delegator"
    assert delegator["subjects"] == [
        {"kind": "ServiceAccount", "name": "job-api", "namespace": "team-b"}
    ]
    assert pod_spec(objects)["serviceAccountName"] == "job-api"
