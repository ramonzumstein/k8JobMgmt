"""Plain data from jobcore. Times are UTC ISO 8601 with a Z suffix."""

from dataclasses import dataclass
from datetime import UTC, datetime


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class JobInfo:
    name: str
    uid: str
    status: str
    command: str
    created_at: datetime | None
    start_time: datetime | None
    completion_time: datetime | None
    owner: str | None = None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "uid": self.uid,
            "status": self.status,
            "command": self.command,
            "createdAt": iso(self.created_at),
            "startTime": iso(self.start_time),
            "completionTime": iso(self.completion_time),
            "owner": self.owner,
        }
