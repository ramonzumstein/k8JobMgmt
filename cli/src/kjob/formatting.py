"""Plain-text output: ages, tables and the inspect report."""

from collections.abc import Sequence
from datetime import datetime

from jobcore.models import iso

from kjob.inspect_data import InspectData

COLUMN_GAP = 3
# "Completed" is the longest status. The STATUS column always has room for it.
STATUS_WIDTH = len("Completed")


def one_line(text: object) -> str:
    return " ".join(str(text).split())


def age(seconds: float) -> str:
    """Whole units: 45s, 2m, 3h, 4d."""
    seconds = max(int(seconds), 0)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def age_since(then: datetime | None, now: datetime) -> str:
    return "-" if then is None else age((now - then).total_seconds())


def render_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    min_widths: Sequence[int] | None = None,
    indent: str = "",
) -> str:
    """Left-aligned columns. Width is the longest cell plus three spaces."""
    minimums = list(min_widths or [0] * len(headers))
    widths = [
        max([len(headers[i]), minimums[i]] + [len(row[i]) for row in rows]) + COLUMN_GAP
        for i in range(len(headers))
    ]
    lines = []
    for row in (headers, *rows):
        cells = [cell.ljust(width) for cell, width in zip(row[:-1], widths, strict=False)]
        lines.append(indent + "".join(cells) + row[-1])
    return "\n".join(lines)


def jobs_table(infos: Sequence, now: datetime) -> str:
    rows = [[i.name, i.status, age_since(i.created_at, now)] for i in infos]
    return render_table(["NAME", "STATUS", "AGE"], rows, min_widths=[0, STATUS_WIDTH, 0])


def _or_dash(value: object) -> str:
    return "-" if value is None or value == "" else str(value)


def render_inspect(data: InspectData, now: datetime) -> str:
    """Six assignment lines first. Extra detail after."""
    info = data.info
    lines = [
        f"Job: {info.name}",
        f"Status: {info.status}",
        f"Pod: {_or_dash(data.pod)}",
        f"Node: {_or_dash(data.node)}",
        f"Restarts: {data.restarts}",
        f"Reason: {_or_dash(data.reason)}",
        f"Attempts: {data.attempts}",
        f"Exit code: {_or_dash(data.exit_code)}",
        f"Message: {_or_dash(one_line(data.message) if data.message else None)}",
        f"Started: {_or_dash(iso(info.start_time))}",
        f"Finished: {_or_dash(iso(info.completion_time))}",
        f"Command: {_or_dash(info.command)}",
    ]
    if not data.events:
        lines.append("Events: -")
    else:
        rows = [[e.type, e.reason, age_since(e.time, now), e.message] for e in data.events]
        lines.append("Events:")
        lines.append(render_table(["TYPE", "REASON", "AGE", "MESSAGE"], rows, indent="  "))
    return "\n".join(lines)
