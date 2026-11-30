from helmutil import api_container, one, pod_spec, render

EXPECTED_CONFIG = {
    "S3_ENDPOINT": "http://seaweedfs.storage.svc.cluster.local:8333",
    "S3_BUCKET": "job-artifacts",
    "S3_REGION": "us-east-1",
    "JOB_IMAGE": "busybox:1.37@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec",
    "JOB_TTL_SECONDS": "3600",
    "JOB_BACKOFF_LIMIT": "0",
    "JOB_ACTIVE_DEADLINE_SECONDS": "3600",
    "JOB_SERVICE_ACCOUNT": "job-runner",
    "JOB_CPU_REQUEST": "50m",
    "JOB_MEMORY_REQUEST": "32Mi",
    "JOB_CPU_LIMIT": "500m",
    "JOB_MEMORY_LIMIT": "256Mi",
    "JOB_TMP_SIZE_LIMIT": "64Mi",
    "CLAIM_TIMEOUT_SECONDS": "120",
    "RESYNC_SECONDS": "30",
    "LOG_LEVEL": "INFO",
    "AUTH_ENABLED": "true",
    "AUTH_AUDIENCE": "job-api",
    "AUTH_CACHE_SECONDS": "30",
}


def env_by_name(objects):
    return {e["name"]: e for e in api_container(objects)["env"]}


def test_default_replica_count_gives_redundancy():
    deployment = one(render(), "Deployment", "job-api")
    assert deployment["spec"]["replicas"] >= 2


def test_rolling_update_never_drops_below_the_desired_count():
    strategy = one(render(), "Deployment", "job-api")["spec"]["strategy"]
    assert strategy["type"] == "RollingUpdate"
    assert strategy["rollingUpdate"] == {"maxUnavailable": 0, "maxSurge": 1}


def test_selector_matches_api_pods_and_never_job_pods():
    deployment = one(render(), "Deployment", "job-api")
    selector = deployment["spec"]["selector"]["matchLabels"]
    assert selector == {
        "app.kubernetes.io/name": "job-api",
        "app.kubernetes.io/instance": "job-api",
    }
    pod_labels = deployment["spec"]["template"]["metadata"]["labels"]
    assert selector.items() <= pod_labels.items()
    assert pod_labels["app.kubernetes.io/managed-by"] != "jobplatform"


def test_container_image_port_and_service_account():
    objects = render()
    container = api_container(objects)
    assert container["image"] == "job-api:dev"
    assert container["imagePullPolicy"] == "IfNotPresent"
    assert container["ports"] == [{"name": "http", "containerPort": 8080, "protocol": "TCP"}]
    assert pod_spec(objects)["serviceAccountName"] == "job-api"


def test_namespace_and_pod_name_come_from_the_downward_api():
    env = env_by_name(render())
    assert env["JOB_NAMESPACE"]["valueFrom"]["fieldRef"]["fieldPath"] == "metadata.namespace"
    assert env["POD_NAME"]["valueFrom"]["fieldRef"]["fieldPath"] == "metadata.name"


def test_s3_credentials_come_from_the_existing_secret():
    env = env_by_name(render())
    assert env["S3_ACCESS_KEY"]["valueFrom"]["secretKeyRef"] == {
        "name": "s3-credentials",
        "key": "accessKey",
    }
    assert env["S3_SECRET_KEY"]["valueFrom"]["secretKeyRef"] == {
        "name": "s3-credentials",
        "key": "secretKey",
    }
    assert "value" not in env["S3_ACCESS_KEY"]
    assert "value" not in env["S3_SECRET_KEY"]


def test_secret_name_follows_the_values():
    env = env_by_name(render("s3.existingSecret=my-s3"))
    assert env["S3_ACCESS_KEY"]["valueFrom"]["secretKeyRef"]["name"] == "my-s3"
    assert env["S3_SECRET_KEY"]["valueFrom"]["secretKeyRef"]["name"] == "my-s3"


def test_config_map_holds_all_other_settings_as_strings():
    objects = render()
    config = one(objects, "ConfigMap", "job-api")
    assert config["data"] == EXPECTED_CONFIG
    assert api_container(objects)["envFrom"] == [{"configMapRef": {"name": "job-api"}}]


def test_every_documented_variable_is_set_exactly_once():
    objects = render()
    names = list(env_by_name(objects)) + list(one(objects, "ConfigMap", "job-api")["data"])
    assert sorted(names) == sorted(
        [
            "JOB_NAMESPACE",
            "POD_NAME",
            "S3_ACCESS_KEY",
            "S3_SECRET_KEY",
            *EXPECTED_CONFIG,
        ]
    )


def test_large_numbers_are_not_rendered_in_exponent_form():
    config = one(render("job.ttlSecondsAfterFinished=1000000"), "ConfigMap", "job-api")
    assert config["data"]["JOB_TTL_SECONDS"] == "1000000"


def test_pods_restart_when_the_config_map_changes():
    def checksum(*sets):
        deployment = one(render(*sets), "Deployment", "job-api")
        return deployment["spec"]["template"]["metadata"]["annotations"]["checksum/config"]

    assert checksum() == checksum()
    assert checksum() != checksum("logLevel=DEBUG")


def test_probes_use_the_health_endpoint():
    container = api_container(render())
    for probe in ("startupProbe", "livenessProbe", "readinessProbe"):
        assert container[probe]["httpGet"] == {"path": "/health", "port": "http"}, probe


def test_container_security_context_is_restricted():
    objects = render()
    pod = pod_spec(objects)["securityContext"]
    assert pod["runAsNonRoot"] is True
    assert pod["runAsUser"] == 10001
    assert pod["seccompProfile"] == {"type": "RuntimeDefault"}
    container = api_container(objects)["securityContext"]
    assert container["readOnlyRootFilesystem"] is True
    assert container["allowPrivilegeEscalation"] is False
    assert container["capabilities"] == {"drop": ["ALL"]}


def test_tmp_is_an_empty_dir():
    objects = render()
    mounts = api_container(objects)["volumeMounts"]
    assert mounts == [{"name": "tmp", "mountPath": "/tmp"}]
    assert pod_spec(objects)["volumes"] == [{"name": "tmp", "emptyDir": {}}]


def test_replicas_spread_across_nodes_without_blocking_scheduling():
    spread = pod_spec(render())["topologySpreadConstraints"]
    assert len(spread) == 1
    assert spread[0]["topologyKey"] == "kubernetes.io/hostname"
    assert spread[0]["whenUnsatisfiable"] == "ScheduleAnyway"
    assert spread[0]["maxSkew"] == 1
    assert spread[0]["labelSelector"]["matchLabels"] == {
        "app.kubernetes.io/name": "job-api",
        "app.kubernetes.io/instance": "job-api",
    }


def test_shutdown_waits_for_endpoints_to_update():
    objects = render()
    assert pod_spec(objects)["terminationGracePeriodSeconds"] == 30
    assert api_container(objects)["lifecycle"]["preStop"] == {"sleep": {"seconds": 5}}


def test_default_resources():
    resources = api_container(render())["resources"]
    assert resources == {
        "requests": {"cpu": "100m", "memory": "128Mi"},
        "limits": {"memory": "256Mi"},
    }


def test_no_secret_volume_is_mounted():
    assert "secret" not in str(pod_spec(render())["volumes"])


def test_service_exposes_port_80_as_http():
    service = one(render(), "Service", "job-api")
    assert service["spec"]["type"] == "ClusterIP"
    assert service["spec"]["ports"] == [
        {"name": "http", "port": 80, "targetPort": "http", "protocol": "TCP"}
    ]
    assert service["spec"]["selector"] == {
        "app.kubernetes.io/name": "job-api",
        "app.kubernetes.io/instance": "job-api",
    }
