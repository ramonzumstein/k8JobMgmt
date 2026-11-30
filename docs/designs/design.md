# Design: Kubernetes Job Management Platform

Status: Implemented (version 0.1.0). The decisions are in `architecture-decisions.md`.
Companion document: `architecture-decisions.md` (issue, decision, rationale and alternatives, D1 to D22)

## 1. Goal

A small platform on a local Kubernetes cluster:
- A REST API (Python, FastAPI) that creates and manages Kubernetes Jobs through the Kubernetes client library, never through `kubectl`.
- A CLI, `kjob`, to create, list and inspect jobs.
- Artifact storage in an S3-compatible store (SeaweedFS), bucket `job-artifacts`.
- Prometheus metrics, alerts and a Grafana dashboard.
- A reproducible environment that another engineer can build by following the README.

Priorities: simple, secure, reliable with multiple replicas, and verifiable.

## 2. Architecture

```
client / kjob writes ──(token)──► NGINX Ingress ──► Service ──► API pods (2+) ──► Kubernetes API
                                 (/jobs, /health)                     │            (Jobs, Pods, TokenReview,
                                                                      │             SubjectAccessReview)
kjob reads (list, inspect, logs, wait) ──(kubeconfig, read only)──────┼──► Kubernetes API
                                                                      └──► SeaweedFS (ns storage,
                                                                                bucket job-artifacts)
Prometheus ──(ServiceMonitor)──► API pods /metrics
```

The API and the Jobs run in one namespace, set at install time, with Pod Security `restricted` enforced. SeaweedFS and its Secrets run in the namespace `storage`, the user ServiceAccounts in `jobplatform-users`, Prometheus and Grafana in `monitoring`, and the ingress controller in `nginx-ingress` (decisions D6, D13, D23).

### Components (`application/src/jobapi/` and shared `jobcore`)

| Component | Responsibility |
|-----------|----------------|
| API layer (FastAPI) | Routes, validation, status codes `200`, `201`, `204`, `400`, `401`, `403`, `404`, `409`, `413`, `429`, `503`, OpenAPI docs inside the cluster (D20) |
| Authenticator | TokenReview and SubjectAccessReview on `jobs.jobplatform.io`, with a short cache (D23) |
| Job service | Builds the Job spec, computes the request hash, applies the idempotency rules |
| Kubernetes wrapper (`jobcore`) | The only code that calls the Kubernetes client. Maps errors to domain errors |
| Completion watcher | Background list-then-watch on labelled Jobs, claim logic, upload orchestration |
| S3 client | Uploads the result artifact |
| Metrics | All Prometheus metrics |
| Logging | Structured JSON logs with a request ID |

`kjob create` and `kjob delete` call the API with a token, so every Job gets the API's validation, chart settings, counters and owner (D24). The read commands use `jobcore` with the user's kubeconfig and need read rights only.

## 3. API behavior

| Endpoint | Behavior |
|----------|----------|
| `POST /jobs` | Body `{name, command}`. `201` created, `200` same name and same command (idempotent retry), `409` same name and different command, `400` invalid, `503` plus `Retry-After: 5` when the Kubernetes API is unavailable |
| `GET /jobs` | `200` with `{"items": [Job, ...]}`. Each Job has name, uid, status (Pending, Running, Completed, Failed), command and timestamps |
| `GET /jobs/{name}` | `200` with the Job, `404` if unknown |
| `DELETE /jobs/{name}` | Foreground delete. `204`, or `404` if unknown. The artifact stays in S3 |
| `GET /health` | Liveness and readiness (D19). Healthy while the process serves and the watcher task is alive. It never calls the Kubernetes API |
| `GET /metrics` | Prometheus metrics |

Job name is the idempotency key (D5). The name must be a valid Kubernetes DNS-1123 label (lowercase letters, digits and `-`, at most 63 characters), otherwise the API returns `400`. The command is limited to 4096 characters and the request body to 16 KiB. A hash of the client-supplied fields (the command) is stored in an annotation on the Job in the same create call. Server defaults such as image and TTL are not hashed, so a rolling upgrade cannot cause a spurious `409`. Responses and errors follow the contract in D20.

Jobs run a fixed, configurable image with `sh -c "<command>"`, `restartPolicy: Never`, a small `backoffLimit` (default 0), `ttlSecondsAfterFinished` (default one hour or more) and `activeDeadlineSeconds` (default one hour) (D8).

## 4. Completion and artifact flow (D4, D11)

1. Every replica lists and then watches Jobs with the managed-by label. After every reconnect it lists again so missed events are caught.
2. When a Job is Completed or Failed and has no `uploaded` annotation, a replica tries to claim it with a patch guarded by `resourceVersion`, setting `claimed-by` and a timestamp. One replica wins.
3. The winner uploads `<job-name>/<job-uid>/result.json` (`Content-Type: application/json`) with `name`, `uid`, `status`, `command`, `startTime`, `completionTime`.
4. After a successful upload the winner finalizes with a conditional patch (guarded by `resourceVersion`) that sets `uploaded=true`. Only the replica whose patch succeeds increments `jobs_completed_total` or `jobs_failed_total`.
5. If the upload fails, it increments `s3_upload_errors_total` and retries with backoff. If the winner crashes, the claim goes stale (default 2 minutes) and another replica takes over. During a long object-store outage several replicas may retry, which is harmless because the key is deterministic and only one finalize patch succeeds.

Assumptions and limits:
- The Job TTL is longer than any realistic period during which all replicas are down.
- A crash between the finalize patch and the counter increment loses one count.
- A Job deleted before it finishes gets no artifact and is not counted.
- Failed Jobs also get an artifact, with status `Failed`.

## 5. Reliability scenarios

| Scenario | Behavior |
|----------|----------|
| Kubernetes API unavailable | Replicas stay in rotation, because probes never call the Kubernetes API (D19). `POST /jobs` returns `503` with `Retry-After` and increments `job_submission_errors_total{reason="k8s_unavailable"}`, and the `k8s_api_reachable` gauge drops to 0. Nothing was created, so a retry is safe. The watcher retries with backoff, re-lists after reconnecting, and catches up on missed completions |
| Client retries after a timeout | The retry finds the Job with the same name and request hash and returns `200`. The window is the Job's lifetime: after the TTL removes the Job, the same name creates a new run |
| Crash right after creating the Job | The hash is already on the Job, so a retry returns `200`. The watcher on any replica handles completion. `jobs_submitted_total` can miss that one submission |
| Two replicas get the same request | Kubernetes rejects the second create atomically with `AlreadyExists`. The loser compares hashes: `200` if equal, `409` if not |
| Crash during upload | Stale claim takeover plus idempotent upload |
| Rolling restart | Graceful shutdown on SIGTERM, PodDisruptionBudget, topology spread |

## 6. Security (D6, D7)

- Namespaced `Role` for the API: `batch/jobs` create, get, list, watch, patch, delete, nothing else. The only cluster-wide grant is the built-in `system:auth-delegator` for TokenReview and SubjectAccessReview (D23).
- Users: Kubernetes tokens for the audience `job-api`. RBAC on the virtual resource `jobs.jobplatform.io` (Role `jobplatform-submitter`) decides what they may do through the API. The Role `jobplatform-viewer` gives the read commands of `kjob` read-only access. Users never get write access to Jobs (D23, D24).
- Pod Security `restricted` is enforced on the namespace of the API and the Jobs.
- Job pods use a separate ServiceAccount with no RBAC and no mounted token, a restricted security context, and CPU and memory limits.
- S3 credentials are generated by the setup script into Secrets and referenced by name (`s3.existingSecret`). The API's identity can only write to `job-artifacts`. The admin and reader identities stay in the namespace `storage`. Nothing appears in Git, the image or Helm values.
- `ResourceQuota` and `NetworkPolicy` are shipped. Kind's default network plugin does not enforce NetworkPolicy, and the README says so.
- No TLS locally: the Ingress ports are bound to 127.0.0.1 (D22).

## 7. Observability (D10, D12, D14)

Metrics:

| Metric | Type | Labels |
|--------|------|--------|
| `jobs_submitted_total` | Counter | none |
| `jobs_completed_total` | Counter | none |
| `jobs_failed_total` | Counter | none |
| `job_submission_errors_total` | Counter | `reason` (`k8s_unavailable`, `internal`) |
| `job_submission_rejected_total` | Counter | `reason` (`conflict`, `invalid`, `quota`) |
| `http_request_duration_seconds` | Histogram | `method`, `route`, `status` |
| `s3_upload_errors_total` | Counter | none |
| `k8s_api_reachable` | Gauge | none |

Histogram buckets: 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5 seconds.

Alerts (`PrometheusRule`): `JobApiDown`, `JobSubmissionErrorsHigh`, `JobFailureRateHigh` (with a minimum job count), `JobApiLatencyHigh` (with a minimum request rate).

Latency SLO: 99% of requests (excluding `/health` and `/metrics`) under 500 ms, as a recording rule. `JobApiLatencyHigh` fires at a looser 95% threshold.

A `ServiceMonitor` makes Prometheus scrape `/metrics`. One Grafana dashboard ships as a ConfigMap, with Grafana on by default and `GRAFANA=false` to turn it off.

## 8. Environment and deployment (D2, D3, D14)

`make cluster-up` does the following:
1. Creates a Kind cluster from `environment/kind-config.tmpl.yaml`: one control-plane node (labelled `ingress-ready=true`, host ports 80 and 443) and two workers, with the node image pinned to `kindest/node:v1.35.8` by digest (D18).
2. Installs the F5 NGINX Ingress Controller with Helm at a pinned version (chart 2.9.1, app 5.8.1). It replaces the community ingress-nginx, which was retired upstream (D18).
3. Generates three S3 identities with `openssl rand` (admin, write-only application, reader) and creates the Secrets only if they do not exist. Deploys SeaweedFS (D17) in the namespace `storage` from our own manifests with a pinned image, a PVC, and an idempotent bucket-creation Job for `job-artifacts`.
4. Installs kube-prometheus-stack at a pinned version, selecting ServiceMonitors and PrometheusRules from all namespaces.
5. Creates the demo user (a ServiceAccount in `jobplatform-users`) and stores a token for it.

The hostname defaults to `jobs.localtest.me`, which resolves to 127.0.0.1. The README gives an `/etc/hosts` fallback.

`make build` builds the image and loads it with `kind load docker-image` (`imagePullPolicy: IfNotPresent`). `make deploy` runs `helm upgrade --install`. `make cluster-down` removes the cluster.

### Helm chart (`helm/job-api/`)

Deployment (2 replicas by default, startup, liveness and readiness probes on `/health`, requests and limits, restricted security context, topology spread), PodDisruptionBudget, Service, Ingress, ConfigMap, ServiceAccounts, Role and RoleBinding, ResourceQuota, NetworkPolicy, ServiceMonitor, PrometheusRule, dashboard ConfigMap. Configurable values include `image.repository/tag`, `replicaCount`, `resources`, `ingress.host`, `s3.endpoint`, `s3.bucket`, `s3.existingSecret`, and the job defaults. The namespace is the Helm release namespace (`helm --namespace`), documented at the top of `values.yaml`, and the Makefile passes it from one `NAMESPACE` variable. The chart passes it to the application as `JOB_NAMESPACE` through the downward API, so the Jobs are created in the namespace the `Role` covers. The Job defaults include `job.activeDeadlineSeconds`.

## 9. CLI (`kjob`, decision D16)

Built with Click. `create` and `delete` call the API with a token. The other commands use `jobcore` and the user's kubeconfig (D24).

| Command | Behavior |
|---------|----------|
| `kjob login [--user U]` | Gets a token for the audience `job-api` (TokenRequest) and stores it |
| `kjob create <name> --command "<cmd>"` | Creates the Job through the API and prints `Job <name> created`. Same name and same command prints "already exists, unchanged" and exits 0. A different command exits non-zero |
| `kjob list [--status S]` | NAME, STATUS, AGE table, optionally filtered |
| `kjob inspect <name>` | `Job`, `Status`, `Pod`, `Node`, `Restarts` and `Reason` lines as in the assignment's example, then `Attempts`, exit code, termination message, start and finish times and recent Kubernetes events |
| `kjob delete <name>` | Deletes the Job and its pods |
| `kjob logs <name> [-f]` | Prints pod logs. Needs `pods/log` on the user's kubeconfig |
| `kjob wait <name> [--timeout]` | Blocks until done. Exit 0 for Completed, non-zero for Failed or timeout |

The default output of `create`, `list` and `inspect` matches the assignment's examples exactly. `Restarts` is the sum of container restart counts across all Pods. With `restartPolicy: Never` a retry is a new Pod, so `Attempts` shows the number of Pods. Global flags: `--namespace`, `--context`. `list` and `inspect` accept `-o json`.`make man` generates `kjob.1` with `click-man`, and the README shows how to install it to `~/.local/share/man/man1/`.

## 10. Testing and verification (D9, D15)

- Unit tests (pytest, mocked Kubernetes client, `moto` for S3): idempotency (`200` and `409`), the claim logic, `503` handling, status mapping, metric increments.
- `make e2e`: against Kind, creates a job, waits for completion, checks the artifact in SeaweedFS, the metrics output and that the dashboard queries run.
- `make stress` (`scripts/stress.py`): load, duplicate-submit test, completion check, percentiles and SLO status.
- `make chaos` (`scripts/chaos.py`): API pod crash, rolling restart, S3 outage, and an opt-in `kube-apiserver` outage. It ends with the same verification as the stress test (one artifact per accepted job, no duplicate Jobs, only expected `503`s). Shared code lives in `scripts/lib/`.
- GitHub Actions workflow: lint, unit tests, `helm lint`, image build, optional e2e on Kind.

## 11. Repository layout (D13)

```
.
├── README.md
├── Makefile
├── .github/workflows/ci.yaml
├── docs/designs/
├── environment/    (kind-config.tmpl.yaml, setup.sh, teardown.sh, user.sh, steps/, seaweedfs/)
├── application/    (Dockerfile, pyproject.toml, src/jobapi, src/jobcore, tests/)
├── cli/            (pyproject.toml, src/kjob, tests/, man/ generated by `make man`)
├── helm/job-api/
└── scripts/        (lib/, stress.py, chaos.py, e2e.sh)
```

## 12. README outline

Prerequisites and WSL install commands. Cluster setup, ingress controller, SeaweedFS and bucket. Build and deploy. API and CLI examples. Access through the Ingress. Reliability behavior: the four scenarios from the assignment (Kubernetes API unavailable, client retry after a timeout, crash right after creating a Job, two replicas receiving the same request). Monitoring approach, the four alerts and why, the latency SLO. Stress and chaos usage. Architecture decisions, assumptions, known limitations.

## 13. Known limitations

- No API authentication.
- The assignment names "ingress-nginx", but that community project was retired in March 2026 and gets no security patches. The maintained F5 NGINX Ingress Controller is used instead (D18). Gateway API is the longer-term migration path.
- The MinIO community edition is discontinued, so SeaweedFS is used (D17).
- Kind does not enforce NetworkPolicy by default.
- Job names are unique per namespace. A name another user holds gives `409`. Per-tenant names belong in a namespace per tenant.
- Counters are per replica and reset on restart (handled by `rate()`). A crash between a Kubernetes write and the matching increment can lose one count.
- Job TTL must exceed any outage of all replicas, or an artifact can be lost.
- The idempotency window is the Job's lifetime. After the TTL removes a Job, the same name creates a new run.
- `GET /jobs` is not paginated.
- Jobs have no output upload (the assignment does not require it) and are stopped by `activeDeadlineSeconds`.
- One namespace for the API and the Jobs. A namespace per tenant is the next step.
- Credentials are static Secrets. An external secrets manager is the production path.
- Memory needs: Kind with three nodes plus Prometheus and Grafana needs a stated minimum Docker or WSL memory limit, which the README gives up front.
