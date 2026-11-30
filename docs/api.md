# API reference

The API is the Deployment `job-api`, reached through the Ingress at `http://jobs.localtest.me`. The Ingress routes only `/jobs` and `/health`. Its contract is decision [D20](designs/architecture-decisions.md#d20-api-contract), authentication is [D23](designs/architecture-decisions.md#d23-authentication-and-authorization).

## Endpoints

The commands below use the Ingress host name. If the name does not resolve on your machine, see [Reaching the service through the Ingress](../README.md#reaching-the-service-through-the-ingress). The responses are real API output from the cluster of `make cluster-up`. The `uid` and the timestamps differ on every run.

| Endpoint | Success | Errors |
|----------|---------|--------|
| `POST /jobs` | `201` created with a `Location` header, `200` same name and same command | `400` invalid or unknown field, `401`, `403`, `409` same name with another command (also when another user holds the name) or the job is still being deleted, `413` body over 16 KiB, `429` job quota exhausted (`Retry-After: 10`), `503` Kubernetes unavailable (`Retry-After: 5`) |
| `GET /jobs` | `200` with `{"items": [...]}`, newest first | `401`, `403`, `503` |
| `GET /jobs/{name}` | `200` | `401`, `403`, `404`, `503` |
| `DELETE /jobs/{name}` | `204` | `401`, `403`, `404`, `503` |
| `GET /health` | `200`, never calls Kubernetes, no token | none |
| `GET /metrics` | Prometheus text, no token. Not routed through the Ingress | none |

A name must be a DNS label (lowercase letters, digits and `-`, at most 63 characters). Names are unique in the namespace for all users. The command has at most 4096 characters and runs as `sh -c "<command>"`. The body has at most 16 KiB, checked by the API and by the Ingress. Unknown fields are rejected. Errors have the form `{"error": {"code": "<code>", "message": "<text>"}}`.

The Job object has `name`, `uid`, `status` (`Pending`, `Running`, `Completed`, `Failed`), `command`, `createdAt`, `startTime`, `completionTime` and `owner`, the Kubernetes user who created it.

## Authentication

Every `/jobs` route needs `Authorization: Bearer <token>` with a Kubernetes token for the audience `job-api`. `make cluster-up` stores one for the user `demo` in `~/.config/kjob/token`. Others come from `kjob login`, `make user-token NAME=<user>` or `kubectl -n jobplatform-users create token <user> --audience=job-api`.

| Route | Verb checked on `jobs.jobplatform.io` |
|-------|----------------------------------------|
| `POST /jobs` | `create` |
| `GET /jobs` | `list` |
| `GET /jobs/{name}` | `get` |
| `DELETE /jobs/{name}` | `delete` |

The examples set the header once:

```bash
AUTH="Authorization: Bearer $(cat ~/.config/kjob/token)"
```

Without a token, with an unknown one, and as a user that is not in a submitter group:

```bash
curl -i -X POST http://jobs.localtest.me/jobs -H 'content-type: application/json' -d '{"name":"x2","command":"true"}'
curl -s -w '\nHTTP %{http_code}\n' http://jobs.localtest.me/jobs -H 'Authorization: Bearer nope'
curl -s -w '\nHTTP %{http_code}\n' http://jobs.localtest.me/jobs -H "Authorization: Bearer $(kubectl -n default create token outsider --audience=job-api)"
```

```text
HTTP/1.1 401 Unauthorized
www-authenticate: Bearer realm="job-api"
{"error":{"code":"unauthenticated","message":"a bearer token is required"}}

{"error":{"code":"unauthenticated","message":"the token is not valid"}}
HTTP 401
{"error":{"code":"forbidden","message":"system:serviceaccount:default:outsider may not list jobs.jobplatform.io"}}
HTTP 403
```

## Examples

Create a job:

```bash
curl -i -X POST http://jobs.localtest.me/jobs -H "$AUTH" -H 'content-type: application/json' -d '{"name":"test-job","command":"sleep 60"}'
```

```text
HTTP/1.1 201 Created
Server: nginx/1.31.10
Content-Type: application/json
location: /jobs/test-job
x-request-id: 4652398fbd2c43acafdeae29881a139b

{"name":"test-job","uid":"1a598346-da95-40d9-8a17-6b3e2499c730","status":"Pending","command":"sleep 60","createdAt":"2026-11-30T13:17:40Z","startTime":null,"completionTime":null,"owner":"system:serviceaccount:jobplatform-users:demo"}
```

The same request again is a retry. It returns `200` with the same `uid`, and no second Job exists:

```bash
curl -s -w '\nHTTP %{http_code}\n' -X POST http://jobs.localtest.me/jobs -H "$AUTH" -H 'content-type: application/json' -d '{"name":"test-job","command":"sleep 60"}'
```

```text
{"name":"test-job","uid":"1a598346-da95-40d9-8a17-6b3e2499c730","status":"Pending","command":"sleep 60","createdAt":"2026-11-30T13:17:40Z","startTime":null,"completionTime":null,"owner":"system:serviceaccount:jobplatform-users:demo"}
HTTP 200
```

The same name with another command is a conflict. An invalid name and an unknown field are rejected:

```bash
curl -s -w '\nHTTP %{http_code}\n' -X POST http://jobs.localtest.me/jobs -H "$AUTH" -H 'content-type: application/json' -d '{"name":"test-job","command":"sleep 90"}'
curl -s -w '\nHTTP %{http_code}\n' -X POST http://jobs.localtest.me/jobs -H "$AUTH" -H 'content-type: application/json' -d '{"name":"Bad_Name","command":"sleep 1"}'
curl -s -w '\nHTTP %{http_code}\n' -X POST http://jobs.localtest.me/jobs -H "$AUTH" -H 'content-type: application/json' -d '{"name":"x1","command":"true","image":"alpine"}'
```

```text
{"error":{"code":"conflict","message":"job test-job already exists with a different command"}}
HTTP 409
{"error":{"code":"invalid_request","message":"name must consist of lowercase letters, digits and '-', and start and end with a letter or digit"}}
HTTP 400
{"error":{"code":"invalid_request","message":"image: Extra inputs are not permitted"}}
HTTP 400
```

Read one job. A few seconds later it runs, and after 60 seconds it is `Completed` with `completionTime` set. A failed command gives `Failed`. Both get an artifact:

```bash
curl -H "$AUTH" http://jobs.localtest.me/jobs/test-job
curl -H "$AUTH" http://jobs.localtest.me/jobs
```

```text
{"name":"test-job","uid":"1a598346-da95-40d9-8a17-6b3e2499c730","status":"Running","command":"sleep 60","createdAt":"2026-11-30T13:17:40Z","startTime":"2026-11-30T13:17:50Z","completionTime":null,"owner":"system:serviceaccount:jobplatform-users:demo"}
{"items":[{"name":"test-job", ...}]}
```

Unknown names and deletion:

```bash
curl -s -w '\nHTTP %{http_code}\n' -H "$AUTH" http://jobs.localtest.me/jobs/no-such-job
curl -s -o /dev/null -w 'HTTP %{http_code}\n' -X DELETE -H "$AUTH" http://jobs.localtest.me/jobs/test-job
```

```text
{"error":{"code":"not_found","message":"Not Found"}}
HTTP 404
HTTP 204
```

Delete removes the Job and its pods. The artifact stays in S3.

## Metrics and OpenAPI

`/metrics` and `/docs` are not routed through the Ingress (`404` there). Inside the cluster:

```bash
kubectl get --raw /api/v1/namespaces/jobs/services/job-api:http/proxy/metrics | grep -E '^(jobs_(submitted|completed|failed)_total|auth_failures_total)'
kubectl -n jobs port-forward svc/job-api 8080:80     # then http://localhost:8080/docs
```

The service proxy reaches one replica. Example of its counters:

```text
jobs_submitted_total 1.0
jobs_completed_total 0.0
jobs_failed_total 0.0
auth_failures_total{reason="missing"} 1.0
auth_failures_total{reason="invalid"} 1.0
auth_failures_total{reason="forbidden"} 1.0
auth_failures_total{reason="unavailable"} 0.0
```

Each replica has its own counters. Prometheus sums them.
