"""Date parsing shared by the tools.

Garmin wants ISO calendar dates. The model is allowed to pass relative shorthand
so it does not have to do date arithmetic in its head and get it wrong.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

_RELATIVE = re.compile(r"^-(\d+)\s*d(?:ays?)?$")

_ACCEPTED = (
    "Accepted formats: an ISO date like 2026-12-01, 'today', 'yesterday', "
    "or an offset like '-7d' meaning seven days ago."
)


def resolve_date(value: str | None, *, default: str = "today") -> str:
    """Normalise a user- or model-supplied date into YYYY-MM-DD."""
    raw = (value if value is not None else default)
    raw = str(raw).strip().lower()
    if not raw:
        raw = default

    today = date.today()
    if raw == "today":
        return today.isoformat()
    if raw == "yesterday":
        return (today - timedelta(days=1)).isoformat()

    match = _RELATIVE.match(raw)
    if match:
        return (today - timedelta(days=int(match.group(1)))).isoformat()

    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError as exc:
        raise ValueError(f"Could not read {value!r} as a date. {_ACCEPTED}") from exc


def resolve_range(
    start_date: str | None,
    end_date: str | None,
    *,
    default_days: int = 7,
) -> tuple[str, str]:
    """Normalise a date range, defaulting to the last `default_days` days."""
    end = resolve_date(end_date, default="today")
    if start_date is None:
        start = (
            date.fromisoformat(end) - timedelta(days=default_days - 1)
        ).isoformat()
    else:
        start = resolve_date(start_date)

    if start > end:
        raise ValueError(
            f"start_date ({start}) is after end_date ({end}); Garmin needs an "
            "inclusive range that runs forwards."
        )
    return start, end
