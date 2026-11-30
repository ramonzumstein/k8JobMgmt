import json
from datetime import timedelta

from kubernetes.client.exceptions import ApiException


def test_list_matches_the_assignment_example_exactly(cluster):
    cluster.add_job("job-123", age=timedelta(minutes=2))
    cluster.batch.set_running("job-123")
    result = cluster.run("list")
    assert result.exit_code == 0
    assert result.stdout == "NAME      STATUS      AGE\njob-123   Running     2m\n"


def test_list_pads_columns_for_several_jobs_and_shows_the_newest_first(cluster):
    cluster.add_job("a-job", age=timedelta(seconds=45))
    cluster.add_job("long-job-name", age=timedelta(hours=3))
    cluster.add_job("old", age=timedelta(days=4))
    cluster.batch.finish("old")
    cluster.add_job("broken", age=timedelta(minutes=10))
    cluster.fail_job("broken")
    result = cluster.run("list")
    assert result.stdout.splitlines() == [
        "NAME            STATUS      AGE",
        "a-job           Pending     45s",
        "broken          Failed      10m",
        "long-job-name   Pending     3h",
        "old             Completed   4d",
    ]


def test_list_filters_by_status_ignoring_case(cluster):
    cluster.add_job("one")
    cluster.add_job("two")
    cluster.batch.finish("two")
    result = cluster.run("list", "--status", "completed")
    assert result.stdout == "NAME   STATUS      AGE\ntwo    Completed   2m\n"


def test_list_rejects_an_unknown_status(cluster):
    result = cluster.run("list", "--status", "Sleeping")
    assert result.exit_code == 2
    assert "Usage: kjob list" in result.stderr
    assert "Invalid value for '--status'" in result.stderr


def test_list_json_has_the_api_shape(cluster):
    cluster.add_job("job-123", "sleep 5")
    result = cluster.run("list", "-o", "json")
    items = json.loads(result.stdout)["items"]
    assert [item["name"] for item in items] == ["job-123"]
    assert set(items[0]) == {
        "name",
        "uid",
        "status",
        "command",
        "createdAt",
        "startTime",
        "completionTime",
        "owner",
    }
    assert items[0]["command"] == "sleep 5"
    assert items[0]["createdAt"] == "2026-11-27T11:58:00Z"


def test_list_of_an_empty_namespace_says_so_on_stderr(cluster):
    result = cluster.run("list")
    assert result.exit_code == 0
    assert result.stdout == ""
    assert result.stderr == "No jobs found in namespace jobs\n"
    assert json.loads(cluster.run("list", "-o", "json").stdout) == {"items": []}


def test_list_ignores_jobs_the_platform_does_not_manage(cluster):
    cluster.add_job("foreign")
    cluster.batch.jobs["foreign"].metadata.labels = {}
    assert cluster.run("list").stdout == ""


def test_list_reports_an_unreachable_cluster_in_one_line(cluster):
    cluster.batch.fail = ApiException(status=500, reason="Internal Server Error")
    result = cluster.run("list")
    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == (
        "Error: Kubernetes unavailable: kubernetes API error 500: Internal Server Error\n"
    )
