# Configuration

Settings of the API, of the tools in this repository, and the optional registry mirror. Chart values and their defaults are in `helm/job-api/values.yaml`. Change them with `helm upgrade job-api helm/job-api -n jobs --reuse-values --set <value>=<setting>`, or edit the file and run `make deploy`.

## API environment variables

The chart passes these environment variables to the API. Defaults come from `helm/job-api/values.yaml`.

| Variable | Chart value | Default |
|----------|-------------|---------|
| `JOB_NAMESPACE` | release namespace | required |
| `POD_NAME` | pod name | `local` |
| `S3_ENDPOINT` | `s3.endpoint` | `http://seaweedfs.storage.svc.cluster.local:8333` |
| `S3_BUCKET` | `s3.bucket` | `job-artifacts` |
| `S3_REGION` | `s3.region` | `us-east-1` |
| `S3_ACCESS_KEY` | Secret `s3.existingSecret`, key `accessKey` | required |
| `S3_SECRET_KEY` | Secret `s3.existingSecret`, key `secretKey` | required |
| `JOB_IMAGE` | `job.image` | `busybox:1.37@sha256:a7dbc319...` (pinned by digest) |
| `JOB_TTL_SECONDS` | `job.ttlSecondsAfterFinished` | `3600` |
| `JOB_BACKOFF_LIMIT` | `job.backoffLimit` | `0` |
| `JOB_ACTIVE_DEADLINE_SECONDS` | `job.activeDeadlineSeconds` | `3600` |
| `JOB_SERVICE_ACCOUNT` | `job.serviceAccountName` | `job-runner` |
| `JOB_CPU_REQUEST` | `job.resources.requests.cpu` | `50m` |
| `JOB_MEMORY_REQUEST` | `job.resources.requests.memory` | `32Mi` |
| `JOB_CPU_LIMIT` | `job.resources.limits.cpu` | `500m` |
| `JOB_MEMORY_LIMIT` | `job.resources.limits.memory` | `256Mi` |
| `JOB_TMP_SIZE_LIMIT` | `job.tmpSizeLimit` | `64Mi` |
| `CLAIM_TIMEOUT_SECONDS` | `claimTimeoutSeconds` | `120` |
| `RESYNC_SECONDS` | `resyncSeconds` | `30` |
| `LOG_LEVEL` | `logLevel` | `INFO` |
| `AUTH_ENABLED` | `auth.enabled` | `true` |
| `AUTH_AUDIENCE` | `auth.audience` | `job-api` |
| `AUTH_CACHE_SECONDS` | `auth.cacheSeconds` | `30` |

A value that is not a number (or, for `AUTH_ENABLED`, not true or false) stops the API at start with a clear message, for example `environment variable RESYNC_SECONDS must be an integer, got 'abc'`.

Chart values without an environment variable: `auth.submitterGroups` and `auth.viewerGroups` (groups bound to the Roles `jobplatform-submitter` and `jobplatform-viewer`, default `system:serviceaccounts:jobplatform-users`), `networkPolicy.blockedNamespaces` (default `storage`, `monitoring`, `nginx-ingress`, `jobplatform-users`, `kube-system`; DNS stays allowed), `ingress.tls.enabled` and `ingress.tls.secretName` (D22).

These variables configure the tools in this repository:

| Variable | Used by | Default |
|----------|---------|---------|
| `CLUSTER_NAME` | Makefile, `environment/`, `scripts/chaos.py` | `jobplatform` |
| `NAMESPACE` | Makefile, `environment/`, `scripts/stress.py`, `scripts/chaos.py` | `jobs` |
| `GRAFANA` | `make cluster-up`, `environment/verify.sh` | `true` |
| `IMAGE_REPO` | `make build`, `make deploy` | `job-api` |
| `IMAGE_TAG` | `make build`, `make deploy` | hash of `application/` |
| `STORAGE_NAMESPACE` | `environment/`, `scripts/` | `storage` |
| `USERS_NAMESPACE` | `environment/`, `scripts/` | `jobplatform-users` |
| `DEMO_USER` | `make cluster-up`, `scripts/` | `demo` |
| `TOKEN_DURATION` | `environment/user.sh` (`make user-token`) | `24h` |
| `KJOB_NAMESPACE` | `kjob` | `jobs` |
| `KJOB_SERVER` | `kjob create`, `kjob delete` | `http://jobs.localtest.me` |
| `KJOB_TOKEN` | `kjob`, `scripts/stress.py`, `scripts/chaos.py` | empty: the token file |
| `KJOB_USE_KUBECONFIG_TOKEN` | `kjob` | empty. `1` sends the kubeconfig's bearer token when no token file exists |
| `KJOB_TOKEN_FILE` | `kjob login`, `environment/user.sh` | `~/.config/kjob/token` |
| `KJOB_USER` | `kjob login` | `demo` |
| `E2E_TOKEN` | `make e2e` | a fresh token of `DEMO_USER` |
| `STRESS_ARGS` | `make stress` | empty |
| `CHAOS_ARGS` | `make chaos` | empty |

## Makefile variables

`CLUSTER_NAME` (default `jobplatform`), `NAMESPACE` (default `jobs`) and `GRAFANA` (default `true`) apply to every target. `VENV` (default `.venv`) is the Python venv every target uses, and `BIN_DIR` (default `~/.local/bin`) is where `make install` links `kjob`. Example: `make cluster-up GRAFANA=false`. A variable on the command line wins over `environment/local.env`.

## Registry mirror (restricted network)

On a restricted network, pulls from docker.io, quay.io and registry.k8s.io are blocked. All images then come from the mirror repository `docker-mirror`. Image names in the chart and manifests stay public. See decision [D21](designs/architecture-decisions.md#d21-registry-mirror).

```bash
docker login mirror.example.com  # dummy host, use your own
cp environment/local.env.example environment/local.env
# Edit environment/local.env: uncomment REGISTRY_MIRROR and replace the dummy
# value mirror.example.com with your mirror host.
make cluster-up
```

The mirror is off by default. `environment/local.env` sets `REGISTRY_MIRROR`. Git ignores the file. With the setting, `make cluster-up` pulls the Kind node image through the mirror, and `environment/registry-mirror.sh` points containerd in every node at the mirror. `make build` pulls the `python` base image through it. The `registry_mirror` check of `make verify-env` confirms the node configuration. To use the public registries, leave the file out or run `make cluster-up REGISTRY_MIRROR=`. After a new `docker login`, run `./environment/registry-mirror.sh` again.
