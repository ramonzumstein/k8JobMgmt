"""Domain errors. The Kubernetes wrapper maps client errors to these."""


class JobError(Exception):
    """Base class. Also used for unexpected Kubernetes errors (HTTP 500)."""


class InvalidRequest(JobError):
    """Bad name or bad command."""


class NotFound(JobError):
    """The Job does not exist, or the platform does not manage it."""


class AlreadyExists(JobError):
    """A Job with this name exists (Kubernetes 409 on create)."""


class VersionConflict(JobError):
    """The resourceVersion changed (Kubernetes 409 on patch)."""


class Conflict(JobError):
    """The name belongs to a Job from a different request."""


class QuotaExceeded(JobError):
    """A ResourceQuota in the namespace rejects the Job (Kubernetes 403)."""


class Unavailable(JobError):
    """The Kubernetes API is down or returns a server error."""


class Unauthenticated(JobError):
    """No token, or a token the cluster does not accept (HTTP 401)."""


class Forbidden(JobError):
    """The caller is known but RBAC denies the action (HTTP 403)."""
