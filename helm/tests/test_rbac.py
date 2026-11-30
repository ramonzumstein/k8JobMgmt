from helmutil import of_kind, one, render


def test_role_grants_exactly_the_documented_rules():
    role = one(render(), "Role", "job-api")
    rules = {
        (tuple(r["apiGroups"]), tuple(r["resources"])): sorted(r["verbs"]) for r in role["rules"]
    }
    assert rules == {
        (("batch",), ("jobs",)): sorted(["create", "get", "list", "watch", "patch", "delete"]),
    }
    # No pods rule: the API reads Jobs only. kjob reads pods with the user's own rights.
    assert len(role["rules"]) == 1


def test_role_never_grants_secrets_logs_events_or_wildcards():
    text = str(one(render(), "Role", "job-api")["rules"])
    for forbidden in ("secrets", "pods/log", "events", "*", "deletecollection", "update"):
        assert forbidden not in text


def test_the_only_cluster_wide_object_binds_the_api_to_auth_delegator():
    objects = render()
    assert of_kind(objects, "ClusterRole") == []
    (binding,) = of_kind(objects, "ClusterRoleBinding")
    assert binding["roleRef"] == {
        "apiGroup": "rbac.authorization.k8s.io",
        "kind": "ClusterRole",
        "name": "system:auth-delegator",
    }
    assert binding["subjects"] == [
        {"kind": "ServiceAccount", "name": "job-api", "namespace": "jobs"}
    ]


def test_no_cluster_wide_rbac_without_authentication():
    objects = render("auth.enabled=false")
    assert of_kind(objects, "ClusterRoleBinding") == []
    assert {r["metadata"]["name"] for r in of_kind(objects, "Role")} == {"job-api"}


def test_submitters_get_only_the_virtual_resource():
    role = one(render(), "Role", "jobplatform-submitter")
    assert role["rules"] == [
        {
            "apiGroups": ["jobplatform.io"],
            "resources": ["jobs"],
            "verbs": ["create", "delete", "get", "list"],
        }
    ]


def test_viewers_can_read_but_never_write_jobs():
    role = one(render(), "Role", "jobplatform-viewer")
    for rule in role["rules"]:
        assert set(rule["verbs"]) == {"get", "list", "watch"}
    resources = {r for rule in role["rules"] for r in rule["resources"]}
    assert resources == {"jobs", "pods", "pods/log", "events"}


def test_user_roles_are_bound_to_the_configured_groups():
    objects = render("auth.submitterGroups={team-a,team-b}", "auth.viewerGroups={auditors}")
    submit = one(objects, "RoleBinding", "jobplatform-submitter")
    assert [s["name"] for s in submit["subjects"]] == ["team-a", "team-b"]
    assert all(s["kind"] == "Group" for s in submit["subjects"])
    view = one(objects, "RoleBinding", "jobplatform-viewer")
    assert [s["name"] for s in view["subjects"]] == ["auditors"]


def test_empty_group_lists_render_no_binding():
    objects = render(values={"auth": {"submitterGroups": [], "viewerGroups": []}})
    assert {b["metadata"]["name"] for b in of_kind(objects, "RoleBinding")} == {"job-api"}


def test_role_binding_binds_the_role_to_the_api_service_account_only():
    binding = one(render(namespace="team-a"), "RoleBinding", "job-api")
    assert binding["roleRef"] == {
        "apiGroup": "rbac.authorization.k8s.io",
        "kind": "Role",
        "name": "job-api",
    }
    assert binding["subjects"] == [
        {"kind": "ServiceAccount", "name": "job-api", "namespace": "team-a"}
    ]


def test_job_runner_has_no_rbac():
    objects = render()
    for binding in of_kind(objects, "RoleBinding"):
        names = [s["name"] for s in binding["subjects"]]
        assert "job-runner" not in names
    assert len(of_kind(objects, "Role")) == 3
