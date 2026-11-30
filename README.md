# Job Management Platform

A small platform on a local Kubernetes cluster (Kind). A REST API creates and manages Kubernetes Jobs through the Kubernetes client library. Callers authenticate with Kubernetes tokens, and Kubernetes RBAC decides what they may do. A CLI, `kjob`, submits jobs through the API and inspects them directly in the cluster. Every finished Job leaves a JSON result in an S3-compatible store. Prometheus metrics, four alerts and a Grafana dashboard show what the platform does.

Quick start, after the [prerequisites](#prerequisites-and-creating-the-environment) are installed:

```bash
make install
make cluster-up
make verify-env
make build-deploy
make e2e
```

What you get: a three-node Kind cluster (one control plane, two workers), the F5 NGINX Ingress Controller, SeaweedFS with the bucket `job-artifacts` in its own namespace, kube-prometheus-stack, a demo user with a stored token, and the API with two replicas at `http://jobs.localtest.me`.

| Namespace | Holds |
|-----------|-------|
| `jobs` | The API, the Jobs, the API's write-only S3 Secret. Pod Security `restricted` is enforced |
| `storage` | SeaweedFS, its identity file, the admin and reader S3 Secrets. Pod Security `baseline` is enforced (SeaweedFS runs as root) |
| `jobplatform-users` | One ServiceAccount per user of the API (the demo user is `demo`) |
| `monitoring` | Prometheus, the Prometheus Operator, kube-state-metrics, Grafana |
| `nginx-ingress` | The ingress controller |

This README covers what you need to set up, run and judge the platform. The details are in `docs/`:

| Page | Content |
|------|---------|
| [docs/prerequisites.md](docs/prerequisites.md) | Install commands for Docker, inotify limits, kind and Helm |
| [docs/configuration.md](docs/configuration.md) | Every environment variable, Makefile variables, the optional registry mirror |
| [docs/api.md](docs/api.md) | Full API reference with real request and response examples |
| [docs/cli.md](docs/cli.md) | Full `kjob` reference, exit codes, JSON output, man page |
| [docs/monitoring.md](docs/monitoring.md) | Metrics, alerts, SLO, dashboard, and how to trigger each alert |
| [docs/testing.md](docs/testing.md) | Every test target, what `make e2e` checks, stress and chaos tests, CI |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Symptoms and fixes |
| [docs/designs/](docs/designs/architecture-decisions.md) | Design and the architecture decisions D1 to D24 |

## Prerequisites and creating the environment

Tested on AlmaLinux 10.1 on WSL2 with systemd. Any Linux host with Docker works.

| Need | Version | Where it comes from |
|------|---------|---------------------|
| Docker Engine | current | [docs/prerequisites.md](docs/prerequisites.md#docker-engine-almalinux-and-other-rhel-family-distributions) |
| inotify limits | raised | [docs/prerequisites.md](docs/prerequisites.md#inotify-limits) |
| kind | v0.33.0 | [docs/prerequisites.md](docs/prerequisites.md#kind-and-helm) |
| Helm | v4.3.2 | [docs/prerequisites.md](docs/prerequisites.md#kind-and-helm) |
| kubectl | v1.37 here | any recent client, see the version skew under [Known limitations](#known-limitations) |
| Python | 3.12 | the host |
| make, curl, openssl | any | the host |

All version pins live in `environment/versions.env`. Resources: at least 8 GB of memory for WSL or Docker, 4 CPUs and 15 GB of free disk.

Create the environment with one command, and check it:

```bash
make cluster-up
make verify-env
```

`make cluster-up` runs the scripts in `environment/steps/` in order. Each one can run again without harm.

| Step | What it does |
|------|--------------|
| `environment/steps/10-cluster.sh` | Kind cluster `jobplatform`, the namespaces above, Pod Security labels on `jobs` |
| `environment/steps/20-ingress.sh` | F5 NGINX Ingress Controller in `nginx-ingress` |
| `environment/steps/30-storage.sh` | S3 Secrets, SeaweedFS and the bucket in `storage` |
| `environment/steps/40-monitoring.sh` | kube-prometheus-stack in `monitoring` |
| `environment/steps/50-users.sh` | The user `demo` and a token for it in `~/.config/kjob/token` |

`make verify-env` prints `PASS` or `FAIL` for 20 checks and ends with `All checks passed.` Among them: the API's S3 identity can write but neither read nor create a bucket, a privileged pod is rejected in `jobs`, and the ports are bound to 127.0.0.1 only. Remove everything with `make cluster-down`. A first `make cluster-up` from public registries took 8 to 19 minutes here (two runs, 475 s and 1113 s), depending on how fast the images download.

Images come from the public registries. On a network that blocks them, set a registry mirror as described in [docs/configuration.md](docs/configuration.md#registry-mirror-restricted-network). It is off by default.

## Ingress controller

The assignment asks for ingress-nginx. The community project `kubernetes/ingress-nginx` was retired in March 2026. Its last release is v1.15.1, its repository is archived, and it gets no security patches. This repository therefore uses the maintained F5 NGINX Ingress Controller (GitHub `nginx/kubernetes-ingress`, app 5.8.1, Helm chart 2.9.1). It is a different project. Standard `Ingress` resources with `ingressClassName: nginx` work unchanged. See decision [D18](docs/designs/architecture-decisions.md#d18-ingress-controller).

Installation is `environment/steps/20-ingress.sh`. It runs `helm upgrade --install` with the pinned chart from `oci://ghcr.io/nginx/charts/nginx-ingress` and the values in `environment/ingress-values.yaml`:

| Setting | Why |
|---------|-----|
| `controller.hostPort.enable: true` with ports 80 and 443 | Kind maps host ports 80 and 443 to the control-plane node (`environment/kind-config.tmpl.yaml`) |
| `controller.nodeSelector` `ingress-ready: "true"` and a control-plane toleration | The controller runs on the node that owns the host ports |
| `controller.service.type: NodePort` | No load balancer exists in Kind |
| `controller.ingressClass.setAsDefaultIngress: true` | The class `nginx` is the default |

The two controllers use different annotation prefixes. This repository sets `nginx.org/client-max-body-size: "16k"` on its Ingress. The community controller reads `nginx.ingress.kubernetes.io/proxy-body-size` for the same limit. A move back to the community controller means renaming the annotations in `helm/job-api/values.yaml` and installing that controller instead of the F5 chart. Gateway API is the longer-term path for both. The F5 controller has no commercial support without NGINX Plus.

## S3 object store and bucket

The assignment gives MinIO as an example of a minimal S3 store. The MinIO community edition is archived, and several sources report that its container images were removed from Docker Hub and quay.io. SeaweedFS (Apache 2.0, actively maintained, official images) is used instead: image `chrislusf/seaweedfs:4.55`, pinned in `environment/versions.env`. The application only needs the S3 API through a configurable endpoint, bucket and credentials, so the store can be replaced without code changes. See decision [D17](docs/designs/architecture-decisions.md#d17-object-store).

`environment/steps/30-storage.sh` does three things, all in the namespace `storage`:

1. `environment/create-secrets.sh` generates random credentials with `openssl rand` and creates Secrets only if they do not exist, so a rerun never rotates them.
2. `environment/seaweedfs/seaweedfs.yaml` deploys one SeaweedFS container with a 2 Gi volume. The Service `seaweedfs.storage` serves the S3 API on port 8333.
3. `environment/seaweedfs/bucket-job.yaml` runs a Job that creates the bucket `job-artifacts` if it is missing.

Three S3 identities exist ([D7](docs/designs/architecture-decisions.md#d7-s3-credential-management)):

| Identity | Secret | Rights | Used by |
|----------|--------|--------|---------|
| admin | `s3-admin-credentials` in `storage` | everything | the bucket Job, cleanup in the test scripts |
| application | `s3-credentials` in `jobs` | write on `job-artifacts` only | the API pods |
| reader | `s3-reader-credentials` in `storage` | read and list on `job-artifacts` | the checks of the test scripts |

`seaweedfs-s3-config` holds the identity file that SeaweedFS reads. No credential is in Git, in an image or in Helm values. `make verify-env` proves that the application identity can write, and can neither read nor create a bucket. Job pods get no S3 credentials, and the NetworkPolicy keeps them away from `storage` (where the network plugin enforces it). A cluster made before SeaweedFS got its own namespace is migrated by `make cluster-up`: the old copy in `jobs` and its artifacts are removed.

Each finished Job has one artifact at `<job-name>/<job-uid>/result.json`:

```json
{
  "name": "test-job",
  "uid": "<kubernetes job uid>",
  "status": "Completed",
  "command": "sleep 60",
  "startTime": "2026-11-27T15:00:00Z",
  "completionTime": "2026-11-27T15:01:00Z"
}
```

To read one by hand (needs the AWS CLI on the host):

```bash
kubectl -n storage port-forward svc/seaweedfs 8333:8333
export AWS_ACCESS_KEY_ID="$(kubectl -n storage get secret s3-reader-credentials -o jsonpath='{.data.accessKey}' | base64 -d)"
export AWS_SECRET_ACCESS_KEY="$(kubectl -n storage get secret s3-reader-credentials -o jsonpath='{.data.secretKey}' | base64 -d)"
aws --endpoint-url http://127.0.0.1:8333 --region us-east-1 s3 ls s3://job-artifacts/test-job/ --recursive
```

Run the port-forward in a second terminal. `make e2e` and `make stress` read artifacts for you.

## Build and deploy

```bash
make build-deploy
```

`make build` builds the image `job-api:dev-<hash>` from `application/` and loads it into Kind with `kind load docker-image`. The tag is a hash of the application files, so pods roll exactly when the code changed. The base image is pinned by digest and the Python dependencies by `application/requirements.lock` (`make lock` regenerates it). `make deploy` runs `helm upgrade --install job-api helm/job-api --namespace jobs --wait`. `make undeploy` removes the release. The Secrets and the bucket stay.

Check the pods and the Ingress:

```bash
kubectl -n jobs get pods -l app.kubernetes.io/instance=job-api -o wide
curl http://jobs.localtest.me/health
```

Expected: two pods `1/1 Running` on two different nodes, and `{"status":"ok"}`.

The chart `helm/job-api` renders the Deployment (two replicas, probes, restricted security context), Service, Ingress (only `/jobs` and `/health`), ConfigMap, a Role limited to Jobs in the release namespace, the ServiceAccount `job-runner` for Job pods (no RBAC, no token), the Roles and RoleBindings for users, one ClusterRoleBinding to the built-in `system:auth-delegator`, a PodDisruptionBudget, a ResourceQuota, a NetworkPolicy, and the monitoring objects described below.

Important chart values, all in `helm/job-api/values.yaml`:

| Value | Default |
|-------|---------|
| `image.repository`, `image.tag` | `job-api`, set by `make deploy` |
| `replicaCount` | `2` |
| `resources` | requests 100m CPU and 128Mi, limit 256Mi |
| `ingress.host` | `jobs.localtest.me` |
| `ingress.tls.enabled`, `ingress.tls.secretName` | `false`, `job-api-tls` |
| `s3.endpoint`, `s3.bucket`, `s3.existingSecret` | `http://seaweedfs.storage.svc.cluster.local:8333`, `job-artifacts`, `s3-credentials` |
| `job.image`, `job.ttlSecondsAfterFinished` | `busybox:1.37` pinned by digest, `3600` |
| `job.resources`, `job.tmpSizeLimit` | requests 50m and 32Mi, limits 500m and 256Mi, `/tmp` 64Mi |
| `auth.enabled`, `auth.audience`, `auth.submitterGroups`, `auth.viewerGroups` | `true`, `job-api`, `system:serviceaccounts:jobplatform-users` for both |

The namespace is the Helm release namespace (`make deploy NAMESPACE=<ns>`). The environment variables these values become are listed in [docs/configuration.md](docs/configuration.md).

## Authentication and users

Every `/jobs` route needs a Kubernetes bearer token for the audience `job-api` ([D23](docs/designs/architecture-decisions.md#d23-authentication-and-authorization)). The API asks Kubernetes who the caller is (TokenReview) and whether RBAC allows the action (SubjectAccessReview on the virtual resource `jobs.jobplatform.io`). Results are cached for 30 seconds. The caller is stored on the Job as its `owner`.

A user is a ServiceAccount in `jobplatform-users`. Every ServiceAccount there is in the group `system:serviceaccounts:jobplatform-users`, which the chart binds to the Role `jobplatform-submitter` (create, list, get and delete through the API) and the Role `jobplatform-viewer` (read-only access for the read commands of `kjob`). No user gets write access to Kubernetes Jobs.

```bash
make user-add NAME=alice          # create the user
make user-token NAME=alice        # print a 24-hour token and store it in ~/.config/kjob/token
make user-del NAME=alice          # delete the user: its tokens stop working within 30 seconds
TOKEN="$(cat ~/.config/kjob/token)"
curl -H "Authorization: Bearer $TOKEN" http://jobs.localtest.me/jobs
```

`make cluster-up` creates the user `demo` and stores its token, so the examples below work at once. Tokens expire: run `kjob login` or `make user-token NAME=demo` for a new one. A token for `job-api` is rejected by the Kubernetes API itself. On a cluster with OIDC, a user's own SSO token works the same way, with groups from the identity provider, if the provider issues it for the audience `job-api`.

## API usage

The full reference with every status code and real responses is [docs/api.md](docs/api.md). If `jobs.localtest.me` does not resolve, see [Reaching the service through the Ingress](#reaching-the-service-through-the-ingress).

| Endpoint | Success | Errors |
|----------|---------|--------|
| `POST /jobs` | `201` created, `200` retry with the same name and command | `400`, `401`, `403`, `409`, `413`, `429`, `503` |
| `GET /jobs` | `200` with `{"items": [...]}` | `401`, `403`, `503` |
| `GET /jobs/{name}` | `200` | `401`, `403`, `404`, `503` |
| `DELETE /jobs/{name}` | `204` | `401`, `403`, `404`, `503` |
| `GET /health` | `200`, never calls Kubernetes, no token | none |
| `GET /metrics` | Prometheus text, no token, not routed through the Ingress | none |

```bash
AUTH="Authorization: Bearer $(cat ~/.config/kjob/token)"
curl -X POST http://jobs.localtest.me/jobs -H "$AUTH" -H 'content-type: application/json' -d '{"name":"test-job","command":"sleep 60"}'
curl -H "$AUTH" http://jobs.localtest.me/jobs
curl -H "$AUTH" http://jobs.localtest.me/jobs/test-job
curl -X DELETE -H "$AUTH" http://jobs.localtest.me/jobs/test-job
```

```text
{"name":"test-job","uid":"c9764aff-bd4d-4cf4-8ced-ba79f6746d8b","status":"Pending","command":"sleep 60","createdAt":"2026-11-27T19:26:12Z","startTime":null,"completionTime":null}
{"items":[{"name":"test-job","uid":"c9764aff-bd4d-4cf4-8ced-ba79f6746d8b","status":"Running","command":"sleep 60","createdAt":"2026-11-27T19:26:12Z","startTime":"2026-11-27T19:26:12Z","completionTime":null}]}
{"name":"test-job","uid":"c9764aff-bd4d-4cf4-8ced-ba79f6746d8b","status":"Completed","command":"sleep 60","createdAt":"2026-11-27T19:26:12Z","startTime":"2026-11-27T19:26:12Z","completionTime":"2026-11-27T19:27:12Z"}
```

The status is one of `Pending`, `Running`, `Completed` or `Failed`. Unknown fields are rejected with `400`, and a body over 16 KiB with `413`, by the API itself and by the Ingress. OpenAPI documentation is served inside the cluster: `kubectl -n jobs port-forward svc/job-api 8080:80`, then `http://localhost:8080/docs`.

## CLI usage (kjob)

```bash
make install
kubectl config use-context kind-jobplatform
kjob list
kjob login        # when the stored token has expired
```

`make install` creates one venv (`.venv` by default) with the API, CLI, test and script dependencies, and links `kjob` into `~/.local/bin`. No venv has to be activated: the link points at the venv's entry point, which uses the venv's Python. On a Windows drive (`/mnt/c`), put the venv on the Linux side with `export VENV=$HOME/.venvs/k8infra` before `make install`.

```text
$ kjob create test-job --command 'sleep 60'
Job test-job created
$ kjob list
NAME       STATUS      AGE
test-job   Running     2m
job-123    Failed      3h
$ kjob inspect job-123
Job: job-123
Status: Failed
Pod: job-123-x72ks
Node: worker-02
Restarts: 3
Reason: OOMKilled
Attempts: 1
Exit code: 137
...
```

`create` and `delete` go through the API with the token, so CLI jobs get the same validation, chart settings, counters and owner as API jobs, and retry when the API is briefly unavailable ([D24](docs/designs/architecture-decisions.md#d24-kjob-writes-through-the-api)). `list`, `inspect`, `logs` and `wait` read the cluster with your kubeconfig and need read rights only. `kjob` also has `logs [-f]`, `wait [--timeout SECONDS]` and `-o json` for `list` and `inspect`. All commands, exit codes and the man page are in [docs/cli.md](docs/cli.md).

## Reaching the service through the Ingress

The Ingress `job-api` routes the host `jobs.localtest.me`, paths `/jobs` and `/health` only, to the Service `job-api`. `/metrics`, `/docs` and `/openapi.json` stay inside the cluster. The name `localtest.me` and all its subdomains resolve to 127.0.0.1 in public DNS, and Kind maps host port 80 to the Ingress controller. So `http://jobs.localtest.me/health` works with no setup on a machine that has internet access.

Without that DNS answer (offline, or a DNS filter), use one of these:

```bash
# Option 1: a hosts entry
echo '127.0.0.1 jobs.localtest.me' | sudo tee -a /etc/hosts

# Option 2: curl resolves the name itself
curl --resolve jobs.localtest.me:80:127.0.0.1 http://jobs.localtest.me/health

# Option 3: send the Host header to the loopback address
curl -H 'Host: jobs.localtest.me' http://127.0.0.1/health
```

The scripts `scripts/e2e.sh`, `scripts/stress.py` and `scripts/chaos.py` use option 3 or `--resolve`, so they need no DNS. Another host name is set with `helm upgrade ... --set ingress.host=<name>` (the Makefile passes no host, the default is in `helm/job-api/values.yaml`). From a Windows browser, WSL forwards `localhost` ports, so `http://jobs.localtest.me/health` also opens there.

## Reliability scenarios

The API runs with at least two replicas. These are the four situations the assignment names, and what happens in each. The code behind them is in `application/src/jobapi/`. The tests and the chaos script check them.

**1. The Kubernetes API is unavailable.** The probes call only `/health`, and `/health` never calls the Kubernetes API ([D19](docs/designs/architecture-decisions.md#d19-health-probes)). So the pods stay ready and stay in the Service. If readiness depended on Kubernetes, all replicas would drop out, and the Ingress would answer `503` itself, without `Retry-After`, and the application would never see the requests. Instead, `POST /jobs` returns `503` with `Retry-After: 5`, `job_submission_errors_total{reason="k8s_unavailable"}` goes up and `k8s_api_reachable` drops to 0. Nothing was created, so the client can retry, and `kjob` retries by itself. The other endpoints that read Kubernetes also return `503`. Authentication needs the Kubernetes API too (TokenReview): a token used in the last 30 seconds still passes the cache, a new one gets `503`. The completion watcher retries with backoff, lists the Jobs again when the connection comes back, and uploads the artifacts of Jobs that finished during the outage. `make chaos` can create this outage on Kind ([docs/testing.md](docs/testing.md#make-chaos)).

**2. A client retries after a timeout.** The Job name is the idempotency key ([D5](docs/designs/architecture-decisions.md#d5-idempotency-of-post-jobs)). The API stores a hash of the command on the Job in the create call. A retry finds the Job, compares the hash, and returns `200` with the existing Job when the command is the same. A different command returns `409`. The window is the life of the Job: after `ttlSecondsAfterFinished` removes it, the same name starts a new run.

**3. The API crashes right after creating the Job.** The hash was written in the same call that created the Job, so a retry on another replica returns `200` and nothing is created twice. Every replica watches the labelled Jobs, so completion and the artifact upload do not depend on the replica that created the Job ([D4](docs/designs/architecture-decisions.md#d4-completion-handling-and-s3-artifact-upload)). Only `jobs_submitted_total` can miss that one submission.

**4. Two replicas get the same request at the same time.** Kubernetes creates a name atomically. The first create wins with `201`. The second gets `AlreadyExists`, compares the hash, and returns `200` for the same command or `409` for another. The duplicate test of `make stress` sends many identical requests at once and checks for exactly one `201`.

How the artifact is written exactly once in effect (D4): every replica lists and watches the Jobs. When a Job finishes, one replica wins a claim made with an annotation patch guarded by the Kubernetes `resourceVersion`. The winner uploads to the fixed key `<name>/<uid>/result.json`, so a retried upload overwrites the same object. Then it sets `uploaded=true` with a second guarded patch, and only the replica whose patch succeeds increments `jobs_completed_total` or `jobs_failed_total`. If the winner crashes, the claim goes stale after `CLAIM_TIMEOUT_SECONDS` (120) and another replica takes over. If S3 is down, the upload is retried with backoff and `s3_upload_errors_total` rises. Rolling restarts are safe because of graceful shutdown on SIGTERM, a PodDisruptionBudget, `maxUnavailable: 0` and a `preStop` pause that lets the Service drop the endpoint first.

## Monitoring, alerts and the latency SLO

Full page: [docs/monitoring.md](docs/monitoring.md). Summary:

- Every replica exposes `/metrics`. A `ServiceMonitor` makes Prometheus (kube-prometheus-stack, namespace `monitoring`) scrape it every 15 seconds. Each event is counted by exactly one replica, so Prometheus sums over replicas.
- Metrics: `jobs_submitted_total`, `jobs_completed_total`, `jobs_failed_total`, `job_submission_errors_total{reason}` (platform errors), `job_submission_rejected_total{reason}` (client errors), `http_request_duration_seconds{method,route,status}`, `s3_upload_errors_total`, `k8s_api_reachable` and `auth_failures_total{reason}`. Every API submission is counted, also those from `kjob`, because `kjob create` goes through the API.
- A `PrometheusRule` in the chart holds four alerts and two recording rules. A Grafana dashboard `Job API` is loaded from a ConfigMap. Alertmanager is not installed, so alerts show in the Prometheus UI only.

| Alert | Fires when | Why |
|-------|------------|-----|
| `JobApiDown` | for 2 minutes a target is down, fewer than 2 replicas are available, or no target exists | The service is gone or has lost redundancy. It is the only alert that works when scraping stops |
| `JobSubmissionErrorsHigh` | `rate(job_submission_errors_total[5m]) > 0` for 5 minutes | The API is up but cannot create jobs (Kubernetes unreachable, broken RBAC). Client mistakes use another metric and never fire it |
| `JobFailureRateHigh` | over 20% of the jobs finished in 15 minutes failed, with at least 5 jobs | The only alert about job execution. A bad user command also fails a job, so it is a signal to look, not proof of a fault |
| `JobApiLatencyHigh` | under 95% of requests answered within 0.5 s over 5 minutes, with at least 0.05 requests per second, for 10 minutes | The API is up but slow. The other alerts cannot see this. The minimum rate avoids alerts on an idle API |

Latency SLO: 99% of API requests (not counting `/health` and `/metrics`) are answered in under 500 ms. The dashboard shows it, and `JobApiLatencyHigh` fires at a looser 95% threshold. The recording rule is `job_api:latency_sli:ratio_rate5m`. The 0.5 s bucket boundary makes the ratio exact. `make stress` measures the same thing from the client side.

Open the tools:

```bash
kubectl -n monitoring port-forward svc/kube-prometheus-stack-prometheus 9090:9090
kubectl -n monitoring port-forward svc/kube-prometheus-stack-grafana 3000:80
kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d; echo
```

Run the first two in separate terminals. Prometheus is then at `http://localhost:9090/alerts` and Grafana at `http://localhost:3000` (user `admin`, the password from the third command). `make chart-rules-test` runs the alert rules against synthetic series with `promtool`, and `make e2e-observability` checks the live cluster. `docs/monitoring.md` shows how to trigger each alert for a demo.

## Architecture decisions

Each decision has the issue, the choice, the reasons and the alternatives in [docs/designs/architecture-decisions.md](docs/designs/architecture-decisions.md).

| # | Topic | Decision |
|---|-------|----------|
| [D1](docs/designs/architecture-decisions.md#d1-implementation-language) | Implementation language | Python |
| [D2](docs/designs/architecture-decisions.md#d2-local-kubernetes-distribution) | Local Kubernetes distribution | Kind |
| [D3](docs/designs/architecture-decisions.md#d3-container-runtime) | Container runtime | Docker Engine in WSL |
| [D4](docs/designs/architecture-decisions.md#d4-completion-handling-and-s3-artifact-upload) | Completion handling and S3 artifact upload | Every replica watches Jobs. An annotation claim and a deterministic S3 key make the upload safe |
| [D5](docs/designs/architecture-decisions.md#d5-idempotency-of-post-jobs) | Idempotency of `POST /jobs` | The Job name is the idempotency key. Same name and same request returns `200`, same name and different request returns `409` |
| [D6](docs/designs/architecture-decisions.md#d6-namespace-and-rbac-scope) | Namespace and RBAC scope | API and Jobs in one namespace with Pod Security `restricted`, SeaweedFS and its Secrets in `storage`, a namespaced `Role`, hardened Job pods |
| [D7](docs/designs/architecture-decisions.md#d7-s3-credential-management) | S3 credential management | Secrets generated by a setup script. Write-only identity for the API. The chart references the Secret by name |
| [D8](docs/designs/architecture-decisions.md#d8-job-image-and-command-execution) | Job image and command execution | One fixed, configurable image. The command runs as `sh -c "<command>"` |
| [D9](docs/designs/architecture-decisions.md#d9-testing-strategy) | Testing strategy | Focused pytest unit tests plus a scripted end-to-end smoke test |
| [D10](docs/designs/architecture-decisions.md#d10-metrics-design) | Metrics design | Four required counters, a separate counter for client rejections, a latency histogram, an S3 error counter, and a Kubernetes reachability gauge |
| [D11](docs/designs/architecture-decisions.md#d11-result-artifact-format-and-s3-key-layout) | Result artifact | JSON at `<job-name>/<job-uid>/result.json` |
| [D12](docs/designs/architecture-decisions.md#d12-alerts-and-latency-kpi) | Alerts and latency KPI | Four alerts shipped as a `PrometheusRule`, and a 99% under 500 ms latency SLO as a recording rule |
| [D13](docs/designs/architecture-decisions.md#d13-repository-layout-and-code-sharing) | Repository layout and code sharing | The layout suggested in the assignment, with a shared `jobcore` module for the API and the CLI |
| [D14](docs/designs/architecture-decisions.md#d14-grafana-dashboard) | Grafana dashboard | One dashboard as code. Grafana is on by default and can be switched off |
| [D15](docs/designs/architecture-decisions.md#d15-optional-extras) | Optional extras | Stress test, chaos script, CI workflow, JSON logs, graceful shutdown and authentication (D23). No HPA or Ansible |
| [D16](docs/designs/architecture-decisions.md#d16-kjob-scope) | `kjob` scope | Click-based CLI with login, create, list, inspect, delete, logs, wait, JSON output and a man page |
| [D17](docs/designs/architecture-decisions.md#d17-object-store) | Object store | SeaweedFS with three S3 identities. MinIO is not used |
| [D18](docs/designs/architecture-decisions.md#d18-ingress-controller) | Ingress controller | F5 NGINX Ingress Controller 5.8.1. The retired community ingress-nginx is not used |
| [D19](docs/designs/architecture-decisions.md#d19-health-probes) | Health probes | One `/health` endpoint for liveness and readiness that never calls the Kubernetes API |
| [D20](docs/designs/architecture-decisions.md#d20-api-contract) | API contract | Defined Job object, status codes, error body and input limits |
| [D21](docs/designs/architecture-decisions.md#d21-registry-mirror) | Registry mirror | Optional. All images through one mirror repository, set in `environment/local.env` |
| [D22](docs/designs/architecture-decisions.md#d22-tls-deferred-loopback-only-exposure) | TLS | Deferred. Loopback-only exposure locally; the chart supports TLS with an existing Secret |
| [D23](docs/designs/architecture-decisions.md#d23-authentication-and-authorization) | Authentication | Kubernetes tokens for the audience `job-api`, TokenReview and SubjectAccessReview on `jobs.jobplatform.io`, Roles bound to groups |
| [D24](docs/designs/architecture-decisions.md#d24-kjob-writes-through-the-api) | `kjob` writes through the API | `create` and `delete` call the API with a token. Read commands stay direct with read-only rights |

## Assumptions

- One developer machine with Docker, at least 8 GB of memory for the cluster, and free host ports 80 and 443.
- `*.localtest.me` resolves to 127.0.0.1, or the hosts entry is added.
- The Job TTL (`job.ttlSecondsAfterFinished`, default 3600 seconds) is longer than any outage of all API replicas. An artifact is uploaded before the TTL removes the Job. If all replicas are down for longer than the TTL, that artifact is lost.
- The Job image `busybox:1.37` (pinned by digest) is pulled from Docker Hub by the Kind nodes when a Job starts. A job command is a shell command that this image can run.
- Users of the API hold a Kubernetes identity: a ServiceAccount in `jobplatform-users` on Kind, or an SSO identity on a cluster with OIDC. Anyone who may submit jobs may run any command the Job image can run, inside the limits of the Job pods.
- Jobs create no output files. The artifact holds metadata (name, status, times), not the output of the command.
- One cluster per machine. The default names (`jobplatform`, `jobs`) are used throughout.

## Known limitations

- No TLS ([D22](docs/designs/architecture-decisions.md#d22-tls-deferred-loopback-only-exposure)). Requests and their bearer tokens travel over plain HTTP between the host and the Ingress. The tokens are short-lived and bound to the audience `job-api`, so a leaked one cannot be used against the Kubernetes API. Mitigation: Kind binds the Ingress ports to 127.0.0.1 only (`make verify-env` checks it with `ports_loopback_only`), so the traffic never leaves the machine. The chart is ready: `ingress.tls.enabled=true` with a `kubernetes.io/tls` Secret named by `ingress.tls.secretName`. Production: TLS at the Ingress with cert-manager and a company CA or Let's Encrypt, HTTP redirected to HTTPS, HSTS, and mTLS inside the cluster through a service mesh if required. As soon as the Ingress listens on a real network interface, TLS is mandatory.
- The assignment names ingress-nginx. The retired community controller is not used, and the maintained F5 NGINX Ingress Controller replaces it (D18). Annotations use the `nginx.org/` prefix. Gateway API is the longer-term migration path.
- The MinIO community edition is discontinued, so SeaweedFS is used (D17). Its image starts as root and switches user with `su-exec`, so `storage` enforces Pod Security `baseline`, not `restricted`. The container drops every capability except `SETUID`, `SETGID` and `CHOWN`, and cannot escalate privileges. One replica, no redundancy.
- Kind's default network plugin does not enforce `NetworkPolicy`. Tested: a pod with the Job label reached SeaweedFS. The manifest for the Job pods ships and takes effect with a plugin such as Calico or Cilium: no ingress, egress to DNS, public addresses and namespaces other than `jobs`, `storage`, `monitoring`, `nginx-ingress`, `jobplatform-users` and `kube-system`. There is no policy yet for the API pods or for SeaweedFS: in a cluster that enforces policies, admitting only the ingress controller and Prometheus to the API, and only the API and the scripts to SeaweedFS, is the next step. Until then, `/metrics` and `/health` can be read by any pod.
- Job names are unique per namespace for all users. A name another user holds gives `409`. Per-tenant names belong in a namespace per tenant (the production path), not in hidden name prefixes, so `kubectl`, artifacts and metrics keep the real names. Any submitter can list and delete every job in the namespace.
- Authentication needs the Kubernetes API (TokenReview). During an outage only tokens in the 30-second cache pass. A revoked grant, a deleted user and an expired token take effect after the cache time.
- The image dependencies are pinned to exact versions in `application/requirements.lock`, without hashes, and the build tools (setuptools) come from `pyproject.toml` ranges. Byte-for-byte rebuilds would need `--require-hashes`.
- Counters are per replica and reset on restart (`rate()` handles that). A crash between a Kubernetes write and the matching counter increment can lose one count.
- The idempotency window is the life of the Job. After the TTL removes the Job, the same name creates a new run.
- The TTL must exceed an outage of all replicas, or an artifact can be lost.
- `GET /jobs` and `kjob list` are not paginated. The TTL keeps the list bounded.
- The API and the Jobs share a namespace. A namespace per tenant, with the API in its own, is the next hardening step.
- Credentials are static Secrets made by a script. An external secrets manager is the production path.
- The host `kubectl` is v1.37, and the cluster nodes run v1.35.8. That is two minor versions of skew, outside the supported range of one. Basic commands work.
- Docker Hub rate limits apply to the images that Kind pulls (see [Troubleshooting](#troubleshooting)).
- There is no Alertmanager. Alerts are visible in the Prometheus UI only. `JobSubmissionErrorsHigh` stays active for up to 5 minutes after the last error and cannot see the first error of a reason, because its series starts at that error.
- `kjob logs` shows the newest pod only. A followed log stream ends after one hour without output. `kjob wait` stops with exit 1 if the API server becomes unreachable.
- Chaos runs change a live cluster. The counter check needs an idle cluster. The `apiserver-outage` scenario works on Kind only.
- Not built, on purpose: pagination of `GET /jobs` (bounded by the TTL and the quota), an informer cache so reads survive a Kubernetes outage, a Lease instead of the wall-clock claim timeout (D4), job counts derived from durable state instead of per-process counters, a distroless API image, and the CI end-to-end job on pull requests (it runs on `main` and by hand).
- The dashboard panels were generated from code and checked by tests, and were not reviewed by eye in a browser.

## Tests and verification

Every check is a `make` target. [docs/testing.md](docs/testing.md) lists what each one covers, what `make e2e` checks, and the stress and chaos options.

| Command | Needs a cluster | Expected |
|---------|-----------------|----------|
| `make app-test app-lint` | no | `passed` with no failures, `All checks passed!` |
| `make cli-test cli-lint` | no | `passed` with no failures, `All checks passed!` |
| `make chart-test chart-lint chart-rules-test` | no | `passed` with no failures, `Chart is valid` |
| `make scripts-test scripts-lint` | no | `passed` with no failures, `All checks passed!` |
| `make readme-check` | no | `README checks passed.` |
| `make verify-env` | yes | `All checks passed.` |
| `make e2e` | yes | `All e2e checks passed.` (includes an out-of-memory job) |
| `make e2e-observability` | yes | `all observability checks passed` |
| `make stress` | yes | `RESULT: PASS` |
| `make chaos` | yes | `RESULT: PASS` |

`make stress` sends load and concurrent duplicate requests and checks exactly one `201` per name. `make chaos` kills an API pod, restarts the Deployment and stops S3 under load. Both then check that every job has exactly one Kubernetes Job and one artifact. The CI workflow `.github/workflows/ci.yaml` runs the cluster-free block on every pull request and the cluster block on pushes to `main`.

## Troubleshooting

The full table is [docs/troubleshooting.md](docs/troubleshooting.md). The most common problems:

| Symptom | Fix |
|---------|-----|
| `kjob` or the tests take 20 s or more to start | The venv is on a Windows drive. Use `export VENV=$HOME/.venvs/k8infra`, then `make install`. |
| `curl: Could not resolve host: jobs.localtest.me` | Use a hosts entry, `--resolve` or a Host header, see [Reaching the service through the Ingress](#reaching-the-service-through-the-ingress). |
| Pods stay `Pending`, nodes crash or restart | Not enough memory or low inotify limits. See [docs/prerequisites.md](docs/prerequisites.md#inotify-limits), or run `make cluster-up GRAFANA=false`. |
| `ImagePullBackOff` or `toomanyrequests` | Docker Hub limits anonymous pulls. Run `docker login` and try again. |

## Version

The repository version is `0.1.0`, stored in `VERSION`. The Python packages (`application/pyproject.toml`, `cli/pyproject.toml`), the Helm chart (`version` and `appVersion` in `helm/job-api/Chart.yaml`) and the API (`app.py`) state the same number. `tests/scripts/test_version.py` fails when one of them differs. To release a new version, change all of them together with `VERSION`.

## Repository map

```text
README.md                    this file
VERSION                      repository version, 0.1.0
Makefile                     all entry points (run `make help`)
.github/workflows/ci.yaml    CI: python, chart, image, e2e on Kind
docs/                        reference pages (see the table at the top) and designs/
environment/                 Kind cluster, ingress, SeaweedFS, monitoring, users, verify.sh
  versions.env               every version pin
  steps/                     the five setup steps
  user.sh                    users of the API (make user-add, user-token, user-del)
  seaweedfs/                 SeaweedFS and bucket Job manifests
application/                 Python package: jobcore (shared) and jobapi (the API), Dockerfile,
                             requirements.lock (exact image dependencies)
cli/                         kjob, the Click command line client
helm/job-api/                the chart (templates, values, dashboard)
helm/tests/                  chart tests and lint script
scripts/
  e2e.sh, e2e_lib.sh         end-to-end check (make e2e)
  e2e_observability.sh       monitoring check (make e2e-observability)
  stress.py, chaos.py        stress test and chaos scenarios
  check_readme.py            README and docs checks (make readme-check)
  lib/                       shared HTTP client, kubectl wrapper, verifier
tests/
  observability/             alert rule and dashboard tests
  scripts/                   tests of stress, chaos, lib, CI workflow, README checker, version
```
