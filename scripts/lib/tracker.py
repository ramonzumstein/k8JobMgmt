"""Thread-safe record of which job names the run sent and which the API accepted."""

import threading
from dataclasses import dataclass, field


@dataclass
class Accepted:
    command: str
    uids: set[str] = field(default_factory=set)


class Tracker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._accepted: dict[str, Accepted] = {}
        self._attempted: set[str] = set()

    def attempt(self, name: str) -> None:
        with self._lock:
            self._attempted.add(name)

    def accept(self, name: str, command: str, uid: str) -> None:
        """Record a 200 or 201 answer. Every answer for a name must carry the same uid."""
        with self._lock:
            self._attempted.add(name)
            entry = self._accepted.setdefault(name, Accepted(command))
            entry.uids.add(uid)

    def accepted(self) -> dict[str, Accepted]:
        with self._lock:
            return {name: Accepted(a.command, set(a.uids)) for name, a in self._accepted.items()}

    def attempted(self) -> set[str]:
        with self._lock:
            return set(self._attempted)

    def unconfirmed(self) -> set[str]:
        """Names sent but never answered with 200 or 201. The Job may or may not exist."""
        with self._lock:
            return self._attempted - set(self._accepted)
