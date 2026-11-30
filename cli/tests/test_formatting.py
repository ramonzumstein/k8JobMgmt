from datetime import UTC, datetime, timedelta

import pytest

from kjob.formatting import age, age_since, one_line, render_table

NOW = datetime(2026, 11, 27, 12, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (-5, "0s"),
        (0, "0s"),
        (45, "45s"),
        (59, "59s"),
        (60, "1m"),
        (119, "1m"),
        (120, "2m"),
        (3599, "59m"),
        (3600, "1h"),
        (3 * 3600 + 59, "3h"),
        (86399, "23h"),
        (86400, "1d"),
        (4 * 86400 + 5, "4d"),
    ],
)
def test_age_uses_one_whole_unit(seconds, expected):
    assert age(seconds) == expected


def test_age_since_handles_a_missing_time():
    assert age_since(None, NOW) == "-"
    assert age_since(NOW - timedelta(minutes=2), NOW) == "2m"


def test_table_pads_columns_to_the_longest_cell_plus_three():
    table = render_table(["NAME", "AGE"], [["a", "1m"], ["longer-name", "2h"]])
    assert table.splitlines() == [
        "NAME          AGE",
        "a             1m",
        "longer-name   2h",
    ]


def test_table_has_no_trailing_spaces_and_honours_minimum_widths():
    table = render_table(["A", "B", "C"], [["x", "y", "z"]], min_widths=[0, 6, 0])
    assert table.splitlines() == ["A   B        C", "x   y        z"]
    assert all(line == line.rstrip() for line in table.splitlines())


def test_one_line_collapses_whitespace_and_newlines():
    assert one_line("a\n  b\tc ") == "a b c"
