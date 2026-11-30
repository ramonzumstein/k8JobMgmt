"""Authentication and authorization through the Kubernetes API (D23).

The client sends a Kubernetes bearer token issued for the audience of the API.
TokenReview says who the caller is. SubjectAccessReview says whether RBAC allows the verb
on the virtual resource jobs.jobplatform.io in the job namespace.
Results are cached for a short time, so a request does not always cost two API calls.
"""

import hashlib
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from jobapi.metrics import Metrics
from jobcore.client import K8sJobs
from jobcore.constants import AUTHZ_GROUP, AUTHZ_RESOURCE
from jobcore.errors import Forbidden, Unauthenticated, Unavailable

MAX_CACHE_ENTRIES = 10_000
MAX_TOKEN_LENGTH = 16_384
# Rejected tokens are cached briefly only. A flood of random tokens then cannot keep
# entries of real users out of the cache for long.
NEGATIVE_CACHE_SECONDS = 5


@dataclass(frozen=True)
class Caller:
    user: str
    groups: tuple[str, ...] = ()


ANONYMOUS = Caller("anonymous")


class Authenticator:
    def __init__(
        self,
        k8s: K8sJobs,
        metrics: Metrics,
        audience: str,
        cache_seconds: int = 30,
        enabled: bool = True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._k8s = k8s
        self._metrics = metrics
        self._audience = audience
        self._ttl = cache_seconds
        self.enabled = enabled
        self._clock = clock
        self._lock = threading.Lock()
        self._who: dict[str, tuple[float, Caller | None]] = {}
        self._may: dict[tuple[str, str], tuple[float, bool]] = {}

    # ------------------------------------------------------------------ cache
    def _get(self, cache: dict, key):
        with self._lock:
            hit = cache.get(key)
            if hit and hit[0] > self._clock():
                return True, hit[1]
        return False, None

    def _put(self, cache: dict, key, value, ttl: float | None = None) -> None:
        with self._lock:
            if len(cache) >= MAX_CACHE_ENTRIES:
                now = self._clock()
                for k in [k for k, (expires, _) in cache.items() if expires <= now]:
                    del cache[k]
                # Still full: drop the oldest tenth. Dicts keep insertion order.
                for k in (
                    list(cache)[: max(1, len(cache) // 10)]
                    if len(cache) >= MAX_CACHE_ENTRIES
                    else []
                ):
                    del cache[k]
            cache.pop(key, None)  # re-insert at the end, so the entry counts as new
            cache[key] = (self._clock() + (self._ttl if ttl is None else ttl), value)

    # ------------------------------------------------------------------ checks
    def _fail(self, reason: str, error: Exception) -> Exception:
        self._metrics.auth_failures.labels(reason).inc()
        return error

    def authenticate(self, header: str | None) -> tuple[str, Caller]:
        """Return (token hash, caller). Raise Unauthenticated or Unavailable."""
        scheme, _, token = (header or "").partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            raise self._fail("missing", Unauthenticated("a bearer token is required"))
        if len(token) > MAX_TOKEN_LENGTH:
            raise self._fail("invalid", Unauthenticated("the token is not valid"))
        key = hashlib.sha256(token.encode()).hexdigest()
        found, caller = self._get(self._who, key)
        if not found:
            try:
                result = self._k8s.review_token(token, self._audience)
            except Unavailable:
                self._metrics.auth_failures.labels("unavailable").inc()
                raise
            caller = Caller(result[0], tuple(result[1])) if result else None
            self._put(
                self._who, key, caller, None if caller else min(self._ttl, NEGATIVE_CACHE_SECONDS)
            )
        if caller is None:
            raise self._fail("invalid", Unauthenticated("the token is not valid"))
        return key, caller

    def authorize(self, header: str | None, verb: str) -> Caller:
        if not self.enabled:
            return ANONYMOUS
        key, caller = self.authenticate(header)
        found, allowed = self._get(self._may, (key, verb))
        if not found:
            try:
                allowed = self._k8s.review_access(
                    caller.user, list(caller.groups), verb, AUTHZ_GROUP, AUTHZ_RESOURCE
                )
            except Unavailable:
                self._metrics.auth_failures.labels("unavailable").inc()
                raise
            self._put(
                self._may, (key, verb), allowed,
                None if allowed else min(self._ttl, NEGATIVE_CACHE_SECONDS),
            )  # fmt: skip
        if not allowed:
            raise self._fail(
                "forbidden",
                Forbidden(f"{caller.user} may not {verb} {AUTHZ_RESOURCE}.{AUTHZ_GROUP}"),
            )
        return caller
