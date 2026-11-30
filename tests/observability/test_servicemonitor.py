from helm_util import of_kind, render, service


def monitors(*args, **kwargs):
    return of_kind(render(*args, **kwargs), "ServiceMonitor")


def test_enabled_by_default_and_renders_one_monitor():
    (sm,) = monitors()
    assert sm["apiVersion"] == "monitoring.coreos.com/v1"
    assert sm["metadata"]["name"] == "job-api"


def test_selects_the_service_by_name_and_instance_only():
    # Job pods carry managed-by=jobplatform. Selector must not use managed-by.
    (sm,) = monitors()
    assert sm["spec"]["selector"]["matchLabels"] == {
        "app.kubernetes.io/name": "job-api",
        "app.kubernetes.io/instance": "job-api",
    }


def test_selector_matches_the_labels_of_the_service():
    docs = render()
    (sm,) = of_kind(docs, "ServiceMonitor")
    wanted = sm["spec"]["selector"]["matchLabels"]
    labels = service(docs)["metadata"]["labels"]
    assert wanted.items() <= labels.items()


def test_scrapes_the_http_port_on_metrics_every_15_seconds():
    (sm,) = monitors()
    (endpoint,) = sm["spec"]["endpoints"]
    assert endpoint["port"] == "http"
    assert endpoint["path"] == "/metrics"
    assert endpoint["interval"] == "15s"
    ports = [p["name"] for p in service(render())["spec"]["ports"]]
    assert endpoint["port"] in ports


def test_interval_is_overridable():
    (sm,) = monitors("--set", "serviceMonitor.interval=30s")
    assert sm["spec"]["endpoints"][0]["interval"] == "30s"


def test_prometheus_job_label_is_the_app_name_taken_from_the_service_label():
    (sm,) = monitors()
    assert sm["spec"]["jobLabel"] == "app.kubernetes.io/name"
    assert service(render())["metadata"]["labels"]["app.kubernetes.io/name"] == "job-api"


def test_disabled_renders_nothing():
    assert monitors("--set", "serviceMonitor.enabled=false") == []


def test_standard_labels_and_extra_labels():
    (sm,) = monitors("--set", "serviceMonitor.labels.release=kube-prometheus-stack")
    labels = sm["metadata"]["labels"]
    assert labels["app.kubernetes.io/name"] == "job-api"
    assert labels["app.kubernetes.io/managed-by"] == "Helm"
    assert labels["release"] == "kube-prometheus-stack"


def test_follows_the_release_name_and_stays_in_the_release_namespace():
    docs = render(release="other", namespace="team-a")
    (sm,) = of_kind(docs, "ServiceMonitor")
    assert sm["metadata"]["name"] == service(docs)["metadata"]["name"] == "other-job-api"
    assert sm["spec"]["selector"]["matchLabels"]["app.kubernetes.io/instance"] == "other"
    assert sm["metadata"].get("namespace", "team-a") == "team-a"
