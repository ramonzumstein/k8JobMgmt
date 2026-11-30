# Troubleshooting

| Symptom | Cause and fix |
|---------|---------------|
| `kjob` or the tests take 20 s or more to start | The `.venv` is on a Windows drive (`/mnt/c`, 9p). Importing `kubernetes` reads thousands of small files and takes about 17 s there. Use a venv on the Linux side: `export VENV=$HOME/.venvs/k8infra`, then `make install`. Measured: `kjob list` 32 s on `/mnt/c`, 1.5 s with the Linux venv. |
| `POST /jobs` answers `429 quota_exceeded` | The namespace ResourceQuota counts Job objects until the TTL removes them. Raise `resourceQuota.jobs` or lower `job.ttlSecondsAfterFinished`. |
| `bind: address already in use` when the cluster is created | Another program holds port 80 or 443. Find it with `sudo ss -ltnp 'sport = :80'`, stop it, then run `make cluster-up` again. Or change `hostPort` in `environment/kind-config.tmpl.yaml` and the URL in `environment/verify.sh` together. |
| Kind nodes crash, `too many open files`, pods restart for no reason | The inotify limits are too low. Set them as in [prerequisites](prerequisites.md#inotify-limits) and run `sudo sysctl --system`. |
| Pods stay `Pending`, the node `OOMKilled`, Docker is slow | Not enough memory. Give WSL or Docker 8 GB or more. Or run `make cluster-down` and then `make cluster-up GRAFANA=false`. |
| `ImagePullBackOff` or `toomanyrequests` | Docker Hub limits anonymous pulls. Run `docker login`, wait, or load the images yourself with `docker pull busybox:1.37` and `kind load docker-image busybox:1.37 --name jobplatform`. |
| `ImagePullBackOff` on `job-api` | The image is not loaded into Kind. Run `make build-deploy` again. |
| `CreateContainerConfigError` on `job-api` | The Secret `s3-credentials` is missing. Run `make cluster-up` (it keeps existing Secrets). |
| `curl: Could not resolve host: jobs.localtest.me` | No DNS answer. Use a hosts entry, `--resolve` or a Host header, see [the Ingress section](../README.md#reaching-the-service-through-the-ingress). |
| `curl` answers `404` from `nginx` | The Ingress host does not match. Check `kubectl -n jobs get ingress job-api` and the `Host` you send. |
| `kubectl` talks to another cluster | Run `kubectl config use-context kind-jobplatform`. `scripts/e2e.sh` refuses any other context. |
| `make chaos` was killed and the API server is down | Restore the manifest: `docker exec jobplatform-control-plane mv /etc/kubernetes/kube-apiserver.yaml.held /etc/kubernetes/manifests/kube-apiserver.yaml`. The kubelet starts it again within a minute. |
| `make readme-check` reports a problem | The README names something the repository lacks. Fix the README or add the file, target or variable. |
| `ModuleNotFoundError: No module named 'boto3'` from `make stress` or `make chaos` | The venv was made by `make cli-install` only, without the API extras. Run `make install`. `pip` itself is only in the venv: use `.venv/bin/pip`, not `pip`. |
| `kjob: command not found` | Run `make install` (or `make cli-install`). It links `kjob` into `~/.local/bin`, which must be on `PATH`. |
| `401 unauthenticated` from the API, or `authentication failed` from `kjob` | No token or an expired one. Run `kjob login`, or `make user-token NAME=demo`. curl needs `-H "Authorization: Bearer $(cat ~/.config/kjob/token)"`. |
| `403 forbidden ... may not create jobs.jobplatform.io` | The user is not in a group of `auth.submitterGroups`. ServiceAccounts in `jobplatform-users` are by default. |
| `503` on every request right after the Kubernetes API went down | Authentication needs the Kubernetes API (TokenReview). Requests with a token used in the last 30 s still pass the cache. |
| `pods "..." is forbidden: violates PodSecurity "restricted"` | The namespace `jobs` enforces Pod Security `restricted`. Run helper pods with a non-root user, `allowPrivilegeEscalation: false`, capabilities dropped and `seccompProfile: RuntimeDefault`, as `s3_run` in `environment/lib.sh` does. |
| `/metrics` or `/docs` answer `404` through the Ingress | On purpose: only `/jobs` and `/health` are routed. Use `kubectl get --raw /api/v1/namespaces/jobs/services/job-api:http/proxy/metrics`, or `kubectl -n jobs port-forward svc/job-api 8080:80` and open `http://localhost:8080/docs`. |
| API pods crash right after `make build` was interrupted, for example `ImportError` on a module that works locally | An interrupted `kind load` can leave a truncated image layer on a node, and containerd keeps reusing it. Seen once: a file of the image was empty on the node. Run `make cluster-down` and `make cluster-up`, then `make build-deploy`. |
