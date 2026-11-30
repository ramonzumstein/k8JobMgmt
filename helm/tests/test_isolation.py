from helmutil import of_kind, one, render

PRIVATE_RANGES = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]


def policy(*sets, **kwargs):
    return one(render(*sets, **kwargs), "NetworkPolicy", "job-api")


def test_quota_limits_object_counts_only():
    quota = one(render(), "ResourceQuota", "job-api")
    assert quota["spec"]["hard"] == {"pods": "30", "count/jobs.batch": "500"}


def test_quota_has_no_compute_keys():
    for key in one(render(), "ResourceQuota")["spec"]["hard"]:
        assert not key.startswith(("requests.", "limits.")), key
        assert key not in ("cpu", "memory", "ephemeral-storage")


def test_quota_follows_the_values():
    quota = one(render("resourceQuota.pods=10", "resourceQuota.jobs=5"), "ResourceQuota")
    assert quota["spec"]["hard"] == {"pods": "10", "count/jobs.batch": "5"}


def test_quota_can_be_disabled():
    assert of_kind(render("resourceQuota.enabled=false"), "ResourceQuota") == []


def test_policy_selects_job_pods_and_not_api_pods():
    objects = render()
    selector = one(objects, "NetworkPolicy", "job-api")["spec"]["podSelector"]
    assert selector == {"matchLabels": {"app.kubernetes.io/managed-by": "jobplatform"}}
    deployment = one(objects, "Deployment", "job-api")
    pod_labels = deployment["spec"]["template"]["metadata"]["labels"]
    assert not selector["matchLabels"].items() <= pod_labels.items()


def test_policy_allows_no_ingress():
    spec = policy()["spec"]
    assert spec["policyTypes"] == ["Ingress", "Egress"]
    assert not spec.get("ingress")


def test_policy_allows_dns():
    rule = policy()["spec"]["egress"][0]
    assert rule["to"] == [
        {
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
            "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
        }
    ]
    assert rule["ports"] == [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}]


def test_policy_allows_other_namespaces_but_not_the_release_namespace():
    rule = policy(namespace="team-a")["spec"]["egress"][1]
    assert rule == {
        "to": [
            {
                "namespaceSelector": {
                    "matchExpressions": [
                        {
                            "key": "kubernetes.io/metadata.name",
                            "operator": "NotIn",
                            "values": [
                                "team-a",
                                "storage",
                                "monitoring",
                                "nginx-ingress",
                                "jobplatform-users",
                                "kube-system",
                            ],
                        }
                    ]
                }
            }
        ]
    }


def test_policy_allows_external_addresses_but_not_cluster_private_ranges():
    rule = policy()["spec"]["egress"][2]
    assert rule == {"to": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": PRIVATE_RANGES}}]}


def test_policy_has_no_other_egress_rules():
    assert len(policy()["spec"]["egress"]) == 3


def test_policy_can_be_disabled():
    assert of_kind(render("networkPolicy.enabled=false"), "NetworkPolicy") == []


def test_blocked_namespaces_follow_the_values():
    text = str(policy("networkPolicy.blockedNamespaces={storage,vault}")["spec"]["egress"][1])
    assert "'storage'" in text and "'vault'" in text
