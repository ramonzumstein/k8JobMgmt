# Monitoring

This page describes how the job API is observed: the metrics, the four alerts, the latency SLO, the Grafana dashboard, and how to look at all of it and trigger each alert for a demo.

## Approach

- Every API replica exposes Prometheus metrics at `/metrics` (port `http`). A `ServiceMonitor` makes the Prometheus from `kube-prometheus-stack` scrape them every 15 seconds. The Prometheus `job` label is `job-api`.
- Each event is counted by exactly one replica, so Prometheus sums the counters over all replicas (`sum(rate(...))`). Counters reset when a pod restarts, and `rate()` and `increase()` handle that.
- The chart ships three things next to the Deployment: the `ServiceMonitor`, a `PrometheusRule` (alerts and recording rules) and a ConfigMap with the Grafana dashboard. All three have an `enabled` switch in `values.yaml`.
- Alertmanager is not installed. Alerts are visible in the Prometheus UI (Alerts page) and in the `ALERTS` series, and they are not sent anywhere.
- The rules are unit-tested with `promtool test rules` on the exact output of `helm template`, so a change to a threshold or an expression fails a test.

Metrics:

| Metric | Type | Meaning |
|--------|------|---------|
| `jobs_submitted_total` | counter | Jobs created (`201` only) |
| `jobs_completed_total`, `jobs_failed_total` | counter | Jobs that finished, counted once |
| `job_submission_errors_total{reason}` | counter | `POST /jobs` failed on the platform side (`k8s_unavailable`, `internal`) |
| `job_submission_rejected_total{reason}` | counter | `POST /jobs` rejected because of the client (`conflict`, `invalid`) or the namespace job quota (`quota`) |
| `http_request_duration_seconds{method,route,status}` | histogram | Request latency, buckets from 10 ms to 5 s |
| `s3_upload_errors_total` | counter | Failed artifact uploads |
| `k8s_api_reachable` | gauge | 1 when the last Kubernetes API call worked |
| `auth_failures_total{reason}` | counter | Requests rejected by authentication or authorization: `missing`, `invalid`, `forbidden`, `unavailable` (D23). No alert: failed logins are not a platform fault |

`/metrics` is not routed through the Ingress. Prometheus scrapes the pods directly. By hand: `kubectl get --raw /api/v1/namespaces/jobs/services/job-api:http/proxy/metrics`.

## The alerts

| Alert | Fires when | Severity | Why this alert |
|-------|-----------|----------|----------------|
| `JobApiDown` | For 2 minutes: a scrape target has `up == 0`, or fewer than 2 Deployment replicas are available, or there is no `up` series at all | critical | The service is unavailable or has lost redundancy. It is the only alert that still works when scraping stops, because the other two need metrics |
| `JobSubmissionErrorsHigh` | `rate(job_submission_errors_total[5m]) > 0` for 5 minutes, per reason | critical | The API is up but cannot create jobs, for example the Kubernetes API is unreachable or the Role is broken. Client mistakes use another metric and never fire it |
| `JobFailureRateHigh` | More than 20% of the jobs that finished in the last 15 minutes failed, and at least 5 jobs finished, for 5 minutes | warning | The only alert about job execution. A user's own bad command also fails a job, so it is a signal to look, not proof of a platform fault |
| `JobApiLatencyHigh` | Less than 95% of requests (not counting `/health` and `/metrics`) finished within 0.5 s over 5 minutes, at least 0.05 requests per second, for 10 minutes | warning | The API is up and creates jobs, but is slow. The error alerts cannot see this. The minimum rate keeps one slow request on an idle API from firing it. The 95% threshold is looser than the 99% SLO, so short blips do not page |

Details that matter:

- `JobApiDown` uses three conditions joined with `or`. `up == 0` gives one alert per failing replica. The replica count comes from kube-state-metrics (`kube_deployment_status_replicas_available`), which sees a pod that is not ready even though it still answers scrapes. `absent(up{...})` covers a missing target or a deleted ServiceMonitor, where `up == 0` has nothing to compare. A one-minute blip does not fire because of the 2 minute wait.
- `JobSubmissionErrorsHigh` follows the 5 minute rate window. A single isolated error does not fire it. Errors that continue for several minutes do, and the alert stays active for up to 5 minutes after the last error because the window still contains it. The first error of a reason after a pod start creates the series at 1, so `rate()` sees the second error, not the first. This does not matter for a sustained problem.
- `JobFailureRateHigh` is written as `failed > 0.2 * finished` and not as a division, so a window with no finished jobs gives no value instead of `NaN`. The minimum of 5 finished jobs keeps one failed job out of two from raising the alert. `increase()` extrapolates, so the counts near the minimum are approximate.
- Each alert has a `summary` and a `description` that names the likely cause and the first thing to check.

All numbers are values of the chart in `helm/job-api/values.yaml`: `prometheusRule.apiDown.for`, `prometheusRule.apiDown.minAvailableReplicas`, `prometheusRule.submissionErrors.window`, `prometheusRule.submissionErrors.for`, `prometheusRule.failureRate.window`, `prometheusRule.failureRate.ratio`, `prometheusRule.failureRate.minJobs`, `prometheusRule.failureRate.for`, `prometheusRule.latency.ratio`, `prometheusRule.latency.minRequestRate`, `prometheusRule.latency.for`, `prometheusRule.slo.target` and `prometheusRule.slo.threshold`. Example: `helm upgrade job-api helm/job-api -n jobs --reuse-values --set prometheusRule.failureRate.minJobs=10`.

## The latency SLO

- **SLI:** the share of API requests answered in under 500 ms, leaving out `/health` and `/metrics`.
- **SLO:** 99% of requests under 500 ms. `JobApiLatencyHigh` fires at a looser 95% threshold.
- Recording rule `job_api:latency_sli:ratio_rate5m` holds the SLI over 5 minutes, per namespace. It is the `le="0.5"` bucket rate divided by the request count rate, and 0.5 s is a bucket boundary, so the ratio is exact. With no API traffic the rule has no value, not `NaN`.
- Recording rule `job_api:latency_slo_target:ratio` is the constant 0.99, so the dashboard can draw the target next to the SLI.
- Read it in the Prometheus UI with the query `job_api:latency_sli:ratio_rate5m`.

## Open Prometheus and Grafana

Prometheus (the Alerts page shows the alert states, Status > Rules shows the rule groups):

```bash
kubectl -n monitoring port-forward svc/kube-prometheus-stack-prometheus 9090:9090
```

Then open <http://localhost:9090/alerts>.

Grafana (only when the cluster was created with `GRAFANA=true`, which is the default):

```bash
kubectl -n monitoring port-forward svc/kube-prometheus-stack-grafana 3000:80
kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-user}' | base64 -d; echo
kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d; echo
```

Open <http://localhost:3000>, log in with that user and password, and open the dashboard **Job API** (Dashboards, search for "Job API"). The password is generated when the cluster is created and is stored only in the Secret `grafana-admin`.

The dashboard has these panels: API targets up, available replicas, Kubernetes API reachable, the latency SLI, request rate by status, latency p50 and p95, the SLI against the SLO target, jobs submitted, completed and failed per minute, submission errors and rejections per minute by reason, and S3 upload errors per minute. A Job execution row adds: alerts firing, quota used, API restarts in the last hour, Jobs active, Jobs by state (active, completed, failed), and failed Job containers by reason (for example `OOMKilled`). The namespace is a dashboard variable.

The Job execution row reads kube-state-metrics. kube-state-metrics reports every Job and pod in the namespace, so the panels join on the label `app.kubernetes.io/managed-by=jobplatform`. That label reaches Prometheus only through `kube-state-metrics.metricLabelsAllowlist` in `environment/monitoring-values.yaml`. The panels with the SLI need the `PrometheusRule` of the chart.

## Trigger each alert for a demo

These steps change the running system, so use the demo cluster. Keep the Prometheus port-forward open and watch <http://localhost:9090/alerts>. The API calls use the ingress:

```bash
api() { curl -s --resolve jobs.localtest.me:80:127.0.0.1 "$@"; }
```

**JobApiDown.** Remove one replica, which leaves one available replica, and wait 2 minutes:

```bash
kubectl -n jobs scale deployment job-api --replicas=1
```

The alert is pending, then firing. `--replicas=0` also fires it, through the missing `up` series. Restore with `kubectl -n jobs scale deployment job-api --replicas=2`.

**JobSubmissionErrorsHigh.** Break the API's permissions, then keep sending submissions for about 8 minutes (5 minutes of wait plus the rate window):

```bash
kubectl -n jobs delete rolebinding job-api
for i in $(seq 1 100); do
  api -o /dev/null -w '%{http_code} ' -X POST http://jobs.localtest.me/jobs \
    -H 'content-type: application/json' -d "{\"name\":\"demo-err-$i\",\"command\":\"sleep 1\"}"
  sleep 5
done
```

The calls return `500`, and `job_submission_errors_total{reason="internal"}` rises. Restore the binding with `helm upgrade job-api helm/job-api -n jobs --reuse-values`. The alert resolves a few minutes after the errors stop.

**JobFailureRateHigh.** Submit more than 5 jobs that fail, and wait about 6 minutes after they finish:

```bash
for i in $(seq 1 8); do
  api -o /dev/null -w '%{http_code} ' -X POST http://jobs.localtest.me/jobs \
    -H 'content-type: application/json' -d "{\"name\":\"demo-fail-$i\",\"command\":\"exit 1\"}"
done
```

With `kjob` the same is `for i in $(seq 1 8); do kjob create demo-fail-$i --command "exit 1"; done`. Remove the jobs afterwards with `kjob delete demo-fail-1` and so on. The alert resolves when the failures leave the 15 minute window.

**JobApiLatencyHigh.** Add latency to every request. A simple way is to starve the pods of CPU:

```bash
helm upgrade job-api helm/job-api -n jobs --reuse-values --set resources.limits.cpu=10m
while true; do api -o /dev/null http://jobs.localtest.me/jobs; sleep 0.1; done
```

Run the loop for about 15 minutes. Restore with `helm upgrade job-api helm/job-api -n jobs --reuse-values --set resources.limits.cpu=null`, or run `make deploy`. The alert resolves when requests are fast again.

## Checks and tests

| Command | Needs | What it checks |
|---------|-------|----------------|
| `make chart-rules-test` | `helm`, `promtool` (`make obs-tools`) | Rendered rules pass `promtool check rules`, the promtool unit tests, the template and dashboard tests, lint |
| `make chart-schema-check` | network | The three templates against the CRD schemas with `kubeconform` |
| `make dashboard-gen` | none | Regenerates `helm/job-api/files/dashboard.json` from `scripts/gen_dashboard.py` |
| `make e2e-observability` | the cluster, a deployed chart | Target up, rules loaded, recording rule has data, dashboard loaded in Grafana |

## Using another Prometheus

The environment of this repository selects monitors and rules from every namespace. A Prometheus installed with the default `kube-prometheus-stack` settings selects only objects labelled with its release. Add the label with `--set serviceMonitor.labels.release=<release>` and `--set prometheusRule.labels.release=<release>`. Without Grafana, install with `--set dashboard.enabled=false`.

## Next steps

An alert on the SLO burn rate and an alert on `s3_upload_errors_total` are not part of this version. Alertmanager is the missing piece for notifications.
