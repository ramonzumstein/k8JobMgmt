from helmutil import of_kind, one, render


def test_ingress_routes_the_host_to_the_service():
    ingress = one(render(), "Ingress", "job-api")
    assert ingress["spec"]["ingressClassName"] == "nginx"
    assert ingress["spec"]["rules"] == [
        {
            "host": "jobs.localtest.me",
            "http": {
                "paths": [
                    {
                        "path": "/jobs",
                        "pathType": "Prefix",
                        "backend": {"service": {"name": "job-api", "port": {"number": 80}}},
                    },
                    {
                        "path": "/health",
                        "pathType": "Exact",
                        "backend": {"service": {"name": "job-api", "port": {"number": 80}}},
                    },
                ]
            },
        }
    ]


def test_metrics_docs_and_openapi_are_not_routed():
    paths = [p["path"] for p in one(render(), "Ingress")["spec"]["rules"][0]["http"]["paths"]]
    for private in ("/", "/metrics", "/docs", "/openapi.json"):
        assert private not in paths


def test_ingress_limits_the_request_body_to_16k():
    annotations = one(render(), "Ingress", "job-api")["metadata"]["annotations"]
    assert annotations == {"nginx.org/client-max-body-size": "16k"}


def test_ingress_host_and_class_follow_the_values():
    ingress = one(render("ingress.host=api.example.test", "ingress.className=other"), "Ingress")
    assert ingress["spec"]["rules"][0]["host"] == "api.example.test"
    assert ingress["spec"]["ingressClassName"] == "other"


def test_empty_class_name_leaves_the_field_out_so_the_default_class_applies():
    ingress = one(render("ingress.className="), "Ingress")
    assert "ingressClassName" not in ingress["spec"]


def test_user_annotations_are_merged_with_the_body_limit():
    values = {"ingress": {"annotations": {"nginx.org/proxy-read-timeout": "30s"}}}
    annotations = one(render(values=values), "Ingress")["metadata"]["annotations"]
    assert annotations == {
        "nginx.org/client-max-body-size": "16k",
        "nginx.org/proxy-read-timeout": "30s",
    }


def test_the_body_limit_can_be_overridden():
    values = {"ingress": {"annotations": {"nginx.org/client-max-body-size": "32k"}}}
    annotations = one(render(values=values), "Ingress")["metadata"]["annotations"]
    assert annotations == {"nginx.org/client-max-body-size": "32k"}


def test_tls_is_off_by_default():
    assert "tls" not in one(render(), "Ingress")["spec"]


def test_tls_uses_the_host_and_the_secret_from_the_values():
    ingress = one(render("ingress.tls.enabled=true", "ingress.host=api.example.test"), "Ingress")
    assert ingress["spec"]["tls"] == [{"hosts": ["api.example.test"], "secretName": "job-api-tls"}]
    other = one(render("ingress.tls.enabled=true", "ingress.tls.secretName=my-cert"), "Ingress")
    assert other["spec"]["tls"][0]["secretName"] == "my-cert"


def test_ingress_can_be_disabled():
    assert of_kind(render("ingress.enabled=false"), "Ingress") == []


def test_pod_disruption_budget_keeps_one_replica_available():
    pdb = one(render(), "PodDisruptionBudget", "job-api")
    assert pdb["apiVersion"] == "policy/v1"
    assert pdb["spec"]["minAvailable"] == 1
    assert pdb["spec"]["selector"]["matchLabels"] == {
        "app.kubernetes.io/name": "job-api",
        "app.kubernetes.io/instance": "job-api",
    }


def test_pod_disruption_budget_accepts_a_percentage():
    pdb = one(render("podDisruptionBudget.minAvailable=50%"), "PodDisruptionBudget")
    assert pdb["spec"]["minAvailable"] == "50%"


def test_pod_disruption_budget_can_be_disabled():
    assert of_kind(render("podDisruptionBudget.enabled=false"), "PodDisruptionBudget") == []
