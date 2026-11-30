# Tests

Every check of the repository is a `make` target. Run them from the repository root.

## Without a cluster

| Command | What it covers | Expected |
|---------|----------------|----------|
| `make app-test app-lint` | API and shared `jobcore` code, ruff | `passed` with no failures, `All checks passed!` |
| `make cli-test cli-lint` | `kjob`, ruff | `passed` with no failures, `All checks passed!` |
| `make chart-test chart-lint` | rendered chart, `helm lint --strict`, `kubeconform` | `passed` with no failures, `Chart is valid` |
| `make chart-rules-test` | alert and recording rules with `promtool`, dashboard tests | `SUCCESS` for every rule file, `passed` with no failures |
| `make chart-schema-check` | ServiceMonitor, PrometheusRule and dashboard against CRD schemas (needs internet) | `Invalid: 0, Errors: 0` |
| `make scripts-test scripts-lint` | stress, chaos, shared `scripts/lib`, CI workflow, README checker, version file | `passed` with no failures, `All checks passed!` |
| `make e2e-selftest` | `scripts/e2e.sh` against the real API code with in-memory fakes | `Dry run passed.` |
| `make readme-check` | README and the pages in `docs/` against the repository | `README checks passed.` |

`make chart-lint` and `make chart-rules-test` need `kubeconform` and `promtool`. `make obs-tools` installs both into `.tools/bin`.

## With the cluster

Run `make cluster-up` and `make build-deploy` first.

| Command | What it covers | Expected |
|---------|----------------|----------|
| `make verify-env` | nodes, ingress, Secrets, SeaweedFS, bucket, S3 rights, Prometheus, Grafana, loopback-only ports | `All checks passed.` |
| `make e2e` | the API through the Ingress (see below) | `All e2e checks passed.` |
| `make e2e-observability` | Prometheus target, loaded rules, recording rule data, Grafana dashboard | `all observability checks passed` |
| `make stress` | load, concurrent duplicates, invariants | `RESULT: PASS` and exit code 0 |
| `make chaos` | pod kill, rolling restart, S3 outage | `RESULT: PASS` and exit code 0 |

`make e2e` (`scripts/e2e.sh`) creates a job through the Ingress and checks:

- authentication: `401` with a Bearer challenge without a token, `401` with a bad token, and the caller as the job's `owner`;
- routing: `/metrics` and `/docs` answer `404` through the Ingress;
- `/health`, the `X-Request-ID` header, `201` with `Location`, a retry with `200` and the same `uid`, `409`, `400`, `404` and the 16 KiB body limit;
- that the job ends `Completed` and its artifact in S3 has the documented fields;
- that `DELETE` removes the job and keeps the artifact;
- a second job that runs out of memory: the API reports `Failed`, the pod shows `OOMKilled` with exit code 137, `kjob inspect` shows the same (skipped when `kjob` is not on `PATH`), and the artifact says `Failed`;
- `kjob create` and `kjob delete` through the API: the job gets the API's owner, and a bad token gives `authentication failed` (skipped when `kjob` is not on `PATH` or `jobs.localtest.me` does not resolve);
- that `/metrics`, read through the API server's service proxy, has the expected series, including `auth_failures_total`.

The token is a fresh one-hour token of the user `demo` (`E2E_TOKEN` overrides it). Artifacts are read with the reader identity of the namespace `storage` and cleaned up with its admin identity. 55 checks passed on a freshly built cluster.

The script refuses any kubectl context other than `kind-jobplatform` and deletes its jobs and artifacts on exit.

## CI

`.github/workflows/ci.yaml` runs the cluster-free targets on every pull request and on pushes to `main`. It runs the cluster block (`make cluster-up`, `make verify-env`, `make build-deploy`, `make e2e`, `make e2e-observability`) on pushes to `main` and on manual dispatch, with Grafana switched off to save memory. Results are in the Actions tab of the GitHub repository.

## Stress and chaos tests

Both scripts talk to the API through the Ingress and use `kubectl` as a test tool (the application itself never does). They share the code in `scripts/lib/` and end with the same verification. Both need the cluster and the deployed chart. Use an idle cluster: the counter check assumes that no other job finishes during the run.

The verification checks these invariants:

- Every accepted job name maps to exactly one Kubernetes Job, and its `uid` equals the `uid` in the API answers.
- Every finished Job has exactly one artifact at `<name>/<uid>/result.json` with the six documented fields and the matching status. No artifact exists for a name the run never sent.
- The jobs counted by `jobs_completed_total` and `jobs_failed_total`, summed over the API pods, are not more than the finished jobs. A crash between a write and a counter increment can lose one count (D4, D10), so the run only fails when the sum is higher than the number of finished jobs. It reports the difference as a warning.
- Only expected HTTP statuses appeared.

### make stress

```bash
make stress
make stress STRESS_ARGS="--jobs 200 --concurrency 40 --command 'sleep 5'"
```

Options of `scripts/stress.py`: `--base-url` (default `http://127.0.0.1:80`), `--host` (default `jobs.localtest.me`), `--namespace`, `--context`, `--jobs`, `--concurrency`, `--command`, `--duplicates`, `--wait-timeout`, `--settle-timeout`, `--request-timeout`, `--keep`, `--strict-slo`, `--summary`, `--token`, `--user`, `--users-namespace`, `--storage-namespace`. Without `--token` (or `KJOB_TOKEN`), the script gets a two-hour token of `--user` (default `demo`) with `kubectl create token`. Phases: load with unique names, then a duplicate-submit test (identical concurrent requests give exactly one `201`, all others `200` and one `uid`, another command on the same name gives `409`, an invalid name gives `400`), then a wait for all jobs to finish, then the verification, then a summary table. A JSON summary goes to `build/stress-summary.json`. Jobs are deleted at the end unless `--keep` is set.

Exit code 0 means every invariant held and the SLO verdict was computed. A missed SLO is a warning, and `--strict-slo` turns it into exit code 1. Exit code 2 means the API or kubectl was not reachable. Output of `make stress` on a freshly built Kind cluster (20 CPUs, WSL2), with authentication on:

```text
== load: 100 jobs, concurrency 20, prefix stress-f99c9b-
== duplicate submit: 20 identical requests
== waiting for 101 jobs to finish (up to 300s)
== verification

stress run f99c9b
jobs accepted          101 (asked for 100)
throughput             171.01 jobs/s over 0.585 s
latency of POST /jobs  p50 99.64 ms, p95 154.54 ms, p99 178.66 ms
status counts          200:19 201:101 400:1 409:1
latency SLO            99% under 500 ms: MET (100.00% of 122 requests)
jobs finished          all (0 pending) after 48.9 s

      check                        detail
PASS  duplicate_one_201_rest_200   20 concurrent requests gave {200: 19, 201: 1}
PASS  duplicate_same_uid           1 uid(s) in the answers
PASS  different_command_gives_409  status 409
PASS  invalid_name_gives_400       status 400
PASS  job_per_name
PASS  uid_matches_api
PASS  no_unknown_jobs
PASS  all_finished
PASS  artifact_present
PASS  artifact_exactly_one
PASS  artifact_content
PASS  no_orphan_artifacts
PASS  counters_not_above_finished  counted 101, finished 101, difference 0
PASS  counters_exact               counted 101 of 101 finished jobs
PASS  http_statuses                0 tolerated inside fault windows

RESULT: PASS
```

### make chaos

```bash
make chaos
make chaos CHAOS_ARGS="--scenario pod-kill --scenario s3-outage"
make chaos CHAOS_ARGS="--scenario apiserver-outage --include-apiserver-outage"
```

Each scenario starts steady background load (new unique jobs, every fourth request repeats an accepted name, and a health probe), injects the fault, waits for recovery, stops the load, waits for all jobs to finish and runs the verification.

| Scenario | Fault | Extra expectation |
|----------|-------|-------------------|
| `pod-kill` | force-deletes a random API pod | the Deployment replaces it |
| `rolling-restart` | `kubectl rollout restart deploy/job-api`, then waits | no request fails except in the allowed way |
| `s3-outage` | scales `deploy/seaweedfs` to 0 for 45 seconds (`--s3-hold`), then back | artifacts appear after the recovery, and no HTTP error is allowed |
| `apiserver-outage` (opt-in) | moves `kube-apiserver.yaml` out of `/etc/kubernetes/manifests` on the node container `<CLUSTER_NAME>-control-plane` with `docker exec`, holds `--apiserver-hold` seconds (60), moves it back | `POST /jobs` answers `503` with `Retry-After`, `/health` stays `200` |

Allowed statuses: outside a fault window only `200` and `201` (and `200` for a retry of an accepted name). Inside a fault window also `502`, `503`, `504` and connection errors. Never `500`, and never `409` for a retry with the same command. A window ends `--grace` seconds (10) after the fault. The `apiserver-outage` scenario needs `--include-apiserver-outage` because it stops the Kubernetes control plane of the whole cluster. The script tolerates its own failing `kubectl` calls during the window, and restores the manifest in a `finally` block, also after Ctrl-C. If the script is killed hard, restore it by hand (see [Troubleshooting](troubleshooting.md)).

Options of `scripts/chaos.py`: `--base-url`, `--host`, `--namespace`, `--cluster-name`, `--context`, `--scenario`, `--include-apiserver-outage`, `--command`, `--rate`, `--retry-every`, `--warmup-jobs`, `--cooldown`, `--grace`, `--s3-hold`, `--apiserver-hold`, `--recover-timeout`, `--wait-timeout`, `--settle-timeout`, `--request-timeout`, `--keep`, `--summary`, `--token`, `--user`, `--users-namespace`, `--storage-namespace`. The token works as for `stress.py`. The `s3-outage` scenario scales `deploy/seaweedfs` in `--storage-namespace`.

Exit code 0 means every scenario passed. The script prints a verdict table per scenario and writes `build/chaos-summary.json`. Output of `make chaos` on a freshly built cluster, with authentication on:

```text
scenario         verdict  jobs  requests  statuses               failed  warnings
pod-kill         PASS     27    97        200:43 201:27 204:27   -       -
rolling-restart  PASS     33    121       200:55 201:33 204:33   -       counters_exact
s3-outage        PASS     98    357       200:161 201:98 204:98  -       -

RESULT: PASS
```

The `counters_exact` warning of `rolling-restart` is the known counter loss of a replaced pod (D4, D10). Jobs, artifacts and the other counters were exact. The opt-in API server outage (`make chaos CHAOS_ARGS="--scenario apiserver-outage --include-apiserver-outage"`), on the same cluster:

```text
      check                        detail
PASS  recovered                    the system came back within the timeout
PASS  job_per_name
PASS  uid_matches_api
PASS  no_unknown_jobs
PASS  all_finished
PASS  artifact_present
PASS  artifact_exactly_one
PASS  artifact_content
PASS  no_orphan_artifacts
PASS  counters_not_above_finished  counted 175, finished 175, difference 0
PASS  counters_exact               counted 175 of 175 finished jobs
PASS  http_statuses                78 tolerated inside fault windows
PASS  outage_503_with_retry_after  55 answers 503, 0 without Retry-After
PASS  outage_health_stayed_200     225 health probes in the window, 0 not 200

scenario          verdict  jobs  requests  statuses                             failed  warnings
apiserver-outage  PASS     175   711       0:23 200:283 201:175 204:175 503:55  -       -

RESULT: PASS
```

During the outage `POST /jobs` answered `503` with `Retry-After`, including when authentication could not reach TokenReview, and `/health` stayed `200`. `make scripts-test` runs the scripts against the real API code with a fake cluster, and `make scripts-lint` lints them.
