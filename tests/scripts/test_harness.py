import json
import urllib.request

from harness import running_sim


def test_real_api_runs_and_finishes_jobs_into_the_dict_store():
    with running_sim(job_seconds=0.2) as sim:
        req = urllib.request.Request(
            f"{sim.base_url}/jobs",
            data=json.dumps({"name": "h1", "command": "echo hi"}).encode(),
            headers={"content-type": "application/json"},
        )
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 201
            uid = json.load(resp)["uid"]
        import time

        deadline = time.time() + 10
        while f"h1/{uid}/result.json" not in sim.artifacts.objects and time.time() < deadline:
            time.sleep(0.1)
        assert sim.artifacts.get_json(f"h1/{uid}/result.json")["status"] == "Completed"
        assert [j["metadata"]["name"] for j in sim.kube.list_jobs()] == ["h1"]
