"""Text tables and the JSON summary."""

import json
import pathlib

from lib.verify import Check


def render_table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [max(len(str(c)) for c in col) for col in zip(headers, *rows, strict=True)]
    lines = ["  ".join(str(h).ljust(w) for h, w in zip(headers, widths, strict=True)).rstrip()]
    for row in rows:
        lines.append("  ".join(str(c).ljust(w) for c, w in zip(row, widths, strict=True)).rstrip())
    return "\n".join(lines)


def check_label(check: Check) -> str:
    if check.ok:
        return "PASS"
    return "WARN" if check.level == "warn" else "FAIL"


def render_checks(checks: list[Check]) -> str:
    rows = [[check_label(c), c.name, c.detail] for c in checks]
    return render_table(["", "check", "detail"], rows)


def checks_as_dicts(checks: list[Check]) -> list[dict]:
    return [
        {"name": c.name, "result": check_label(c), "detail": c.detail, "level": c.level}
        for c in checks
    ]


def write_json(path: str, data: dict) -> pathlib.Path:
    target = pathlib.Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    return target
