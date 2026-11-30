"""Labels and annotations. The API, the CLI and the watcher share them."""

LABEL_MANAGED_BY = "app.kubernetes.io/managed-by"
MANAGED_BY_VALUE = "jobplatform"
MANAGED_SELECTOR = f"{LABEL_MANAGED_BY}={MANAGED_BY_VALUE}"

ANN_REQUEST_HASH = "jobplatform.io/request-hash"
ANN_COMMAND = "jobplatform.io/command"
ANN_CLAIMED_BY = "jobplatform.io/claimed-by"
ANN_CLAIMED_AT = "jobplatform.io/claimed-at"
ANN_UPLOADED = "jobplatform.io/uploaded"
# Who submitted the Job: the full user name, and a label-safe form for selectors.
ANN_OWNER = "jobplatform.io/owner"
LABEL_OWNER = "jobplatform.io/owner"

# Virtual resource for authorization (D23). RBAC compares strings, no such API exists.
AUTHZ_GROUP = "jobplatform.io"
AUTHZ_RESOURCE = "jobs"
# Defaults for tokens of the users (D23). The chart value auth.audience must match.
AUTH_AUDIENCE = "job-api"
USERS_NAMESPACE = "jobplatform-users"

# Kubernetes puts this label on every pod of a Job.
POD_LABEL_JOB_NAME = "job-name"

STATUS_PENDING = "Pending"
STATUS_RUNNING = "Running"
STATUS_COMPLETED = "Completed"
STATUS_FAILED = "Failed"
