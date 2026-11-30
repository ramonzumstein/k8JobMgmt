import pytest
from helmutil import HelmError, notes, render


@pytest.mark.parametrize(
    "setting, message",
    [
        ("replicaCount=0", "/replicaCount"),
        ("replicaCount=-1", "/replicaCount"),
        ("replicaCount=two", "/replicaCount"),
        ("replicaCount=1.5", "/replicaCount"),
        ("ingress.enabled=yes", "/ingress/enabled"),
        ("ingress.host=", "/ingress/host"),
        ("image.tag=123", "/image/tag"),
        ("image.pullPolicy=Sometimes", "/image/pullPolicy"),
        ("s3.existingSecret=", "/s3/existingSecret"),
        ("s3.endpoint=seaweedfs:8333", "/s3/endpoint"),
        ("s3.existingSecrte=typo", "existingSecrte"),
        ("job.backoffLimit=-1", "/job/backoffLimit"),
        ("resourceQuota.pods=0", "/resourceQuota/pods"),
        ("podDisruptionBudget.enabled=1", "/podDisruptionBudget/enabled"),
        ("logLevel=TRACE", "/logLevel"),
    ],
)
def test_the_schema_rejects_bad_values(setting, message):
    with pytest.raises(HelmError, match="don't meet the specifications") as error:
        render(setting)
    assert message in str(error.value)


def test_the_schema_accepts_a_percentage_for_minimum_available():
    assert render("podDisruptionBudget.minAvailable=50%")


def test_notes_name_the_namespace_the_secret_and_the_url():
    text = notes(namespace="team-a")
    assert "kubectl --namespace team-a get pods" in text
    assert 'Secret "s3-credentials"' in text
    assert "curl http://jobs.localtest.me/health" in text


def test_notes_use_a_port_forward_when_the_ingress_is_disabled():
    text = notes("ingress.enabled=false")
    assert "port-forward service/job-api 8080:80" in text
    assert "jobs.localtest.me" not in text
