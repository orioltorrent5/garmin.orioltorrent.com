"""MCP server exposing the Garmin Connect Personal API.

Garmin's own SDK offers 27 operations. Rather than registering 27 near-identical
tools -- which measurably degrades how reliably a model picks the right one --
they are grouped into nine tools along the lines the data actually falls on:
activities, single-day health, multi-day health, profile, cycle tracking, and a
raw escape hatch for anything Garmin adds later.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Literal

from garmin_personal_api import GarminPersonalApiClient
from garmin_personal_api.errors import HttpError
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from garmin_mcp import __version__
from garmin_mcp.auth import GarminAuthError, GarminSession
from garmin_mcp.compact import DEFAULT_MAX_ITEMS, wrap
from garmin_mcp.dates import resolve_date, resolve_range

INSTRUCTIONS = """\
Read-only access to the signed-in user's own Garmin Connect data through
Garmin's official Personal API.

Dates accept ISO (2026-12-01), 'today', 'yesterday' or an offset like '-7d'.
Date ranges are inclusive and default to the last 7 days.

Long time series (heart rate, Body Battery, stress) are downsampled to keep
responses readable; the reply says so under `_downsampled`. Pass
full_detail=true when you genuinely need every sample, such as computing an
exact maximum.

Every tool is a read except garmin_download_activity, which writes a .zip to
disk and returns its path.
"""

server = MCPServer(
    name="garmin",
    version=__version__,
    instructions=INSTRUCTIONS,
)

SESSION = GarminSession()


# --------------------------------------------------------------------------
# error translation
# --------------------------------------------------------------------------

_KEY_PAGE = "https://connect.garmin.com/app/settings/personalApiToken"


def _describe(exc: HttpError) -> str:
    """Turn a bare HTTP status into something the model can act on."""
    code = exc.status_code
    if code in (401, 403):
        return (
            f"Garmin refused the request (HTTP {code}). The Personal API key has "
            f"probably expired or been deleted -- check it at {_KEY_PAGE}."
        )
    if code == 404:
        return (
            "Garmin has no such record (HTTP 404). Check the activity id, or the "
            "date may fall outside what the account holds."
        )
    if code == 429:
        return (
            "Garmin is rate limiting this key (HTTP 429). Wait a little before "
            "retrying, and prefer one wide date range over many single-day calls."
        )
    if 500 <= code < 600:
        return f"Garmin's API is failing (HTTP {code}). This is on their side; retry later."
    detail = exc.response_text.strip()
    return f"Garmin returned HTTP {code}" + (f": {detail[:400]}" if detail else ".")


def _date(value: str | None, *, default: str = "today") -> str:
    """Resolve a date, reporting a bad one as a readable tool error."""
    try:
        return resolve_date(value, default=default)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


def _range(start_date: str | None, end_date: str | None) -> tuple[str, str]:
    """Resolve a date range, reporting a bad one as a readable tool error."""
    try:
        return resolve_range(start_date, end_date)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


def _run(operation: Callable[[GarminPersonalApiClient], Any]) -> Any:
    """Execute against Garmin, converting failures into readable messages."""
    try:
        return SESSION.execute(operation)
    except GarminAuthError as exc:
        raise ToolError(str(exc)) from exc
    except HttpError as exc:
        raise ToolError(_describe(exc)) from exc


# --------------------------------------------------------------------------
# activities
# --------------------------------------------------------------------------

@server.tool()
def garmin_search_activities(
    start_date: str | None = None,
    end_date: str | None = None,
    activity_type: str | None = None,
    activity_sub_type: str | None = None,
    limit: int = 20,
    offset: int = 0,
    full_detail: bool = False,
) -> dict[str, Any]:
    """Search the user's workouts and return summaries, newest first.

    Use this to answer "what did I do last week", to find an activity's id before
    calling garmin_get_activity, or to total distance or time over a period.

    Args:
        start_date: Earliest date to include. Defaults to no lower bound.
        end_date: Latest date to include. Defaults to no upper bound.
        activity_type: Filter by type, e.g. running, cycling, swimming.
            Call garmin_get_activity_types for the exact values Garmin accepts.
        activity_sub_type: Narrower filter, e.g. treadmill_running.
        limit: How many to return, 1-100.
        offset: Skip this many results, for paging through a long history.
        full_detail: Return every field rather than a thinned response.
    """
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    start = _date(start_date) if start_date is not None else None
    end = _date(end_date) if end_date is not None else None

    payload = _run(
        lambda c: c.search_activities(
            start=offset,
            limit=limit,
            start_date=start,
            end_date=end,
            activity_type=activity_type,
            activity_sub_type=activity_sub_type,
        )
    )
    result = wrap(payload, full_detail=full_detail)
    result["query"] = {
        "start_date": start,
        "end_date": end,
        "activity_type": activity_type,
        "activity_sub_type": activity_sub_type,
        "limit": limit,
        "offset": offset,
    }
    return result


@server.tool()
def garmin_get_activity(
    activity_id: str,
    include_workouts: bool = False,
    full_detail: bool = False,
) -> dict[str, Any]:
    """Return the full detail of one activity: splits, laps, zones and metrics.

    Args:
        activity_id: Garmin's numeric id, as returned by garmin_search_activities.
        include_workouts: Also fetch the structured workout steps, when the
            activity followed a planned session.
        full_detail: Return every sample rather than a thinned response.
    """
    activity = _run(lambda c: c.get_activity(activity_id))
    result = wrap(activity, full_detail=full_detail)
    result["activity_id"] = activity_id

    if include_workouts:
        workouts = _run(lambda c: c.get_activity_workouts(activity_id))
        result["workouts"] = wrap(workouts, full_detail=full_detail)["data"]
    return result


@server.tool()
def garmin_get_activity_types() -> dict[str, Any]:
    """List the activity type and sub-type keys Garmin accepts as filters.

    Call this before filtering garmin_search_activities by type, so the filter
    uses a value Garmin recognises rather than a guess.
    """
    return wrap(_run(lambda c: c.get_activity_types()), full_detail=True)


@server.tool()
def garmin_download_activity(
    activity_id: str,
    output_path: str | None = None,
) -> dict[str, Any]:
    """Download one activity's original file (FIT inside a .zip) to disk.

    Returns the path written, not the file contents, since the payload is binary.
    Use this when the user wants the raw file for another tool; the per-second
    streams inside it are not readable through this server.

    Args:
        activity_id: Garmin's numeric id for the activity.
        output_path: Where to write the .zip. Defaults to the user's Downloads
            folder, or the working directory if that does not exist.
    """
    if output_path:
        target = Path(output_path).expanduser()
        if target.is_dir():
            target = target / f"garmin-activity-{activity_id}.zip"
    else:
        downloads = Path.home() / "Downloads"
        base = downloads if downloads.is_dir() else Path.cwd()
        target = base / f"garmin-activity-{activity_id}.zip"

    target.parent.mkdir(parents=True, exist_ok=True)
    blob = _run(lambda c: c.download_activity(activity_id))
    target.write_bytes(blob)
    return {
        "activity_id": activity_id,
        "path": str(target.resolve()),
        "bytes": len(blob),
        "format": "zip archive containing the original FIT file",
    }


# --------------------------------------------------------------------------
# health: one day
# --------------------------------------------------------------------------

DailyMetric = Literal[
    "summary",
    "sleep",
    "hrv",
    "heart_rate",
    "spo2",
    "fitness_age",
    "food_log",
]

_DAILY: dict[str, Callable[[GarminPersonalApiClient, str], Any]] = {
    "summary": lambda c, d: c.get_daily_summaries(d, d),
    "sleep": lambda c, d: c.get_daily_sleep(d),
    "hrv": lambda c, d: c.get_daily_hrv(d),
    "heart_rate": lambda c, d: c.get_daily_heart_rate(d),
    "spo2": lambda c, d: c.get_daily_spo2(d),
    "fitness_age": lambda c, d: c.get_fitness_age(d),
    "food_log": lambda c, d: c.get_daily_food_logs(d),
}


@server.tool()
def garmin_get_daily_health(
    metric: DailyMetric,
    date: str | None = None,
    full_detail: bool = False,
    max_items: int = DEFAULT_MAX_ITEMS,
) -> dict[str, Any]:
    """Return one health metric for a single day, in full detail.

    Prefer this over garmin_get_health_range when the question is about one
    specific night or day, because it returns the within-day detail -- sleep
    stages, overnight HRV readings, the heart-rate curve -- that the range
    version collapses into a daily figure.

    Args:
        metric: Which measurement to fetch.
            summary: steps, calories, intensity minutes, resting heart rate.
            sleep: stages, duration, sleep score, overnight movement.
            hrv: overnight HRV readings plus the status Garmin derives.
            heart_rate: the day's heart-rate curve and resting value.
            spo2: blood oxygen readings and acclimation.
            fitness_age: fitness age and the inputs behind it.
            food_log: logged nutrition.
        date: Which day. Defaults to today.
        full_detail: Return every sample rather than a thinned response.
        max_items: Cap on samples kept per series when thinning.
    """
    if metric not in _DAILY:
        raise ToolError(
            f"Unknown metric {metric!r}. Choose one of: {', '.join(sorted(_DAILY))}."
        )
    day = _date(date)
    payload = _run(lambda c: _DAILY[metric](c, day))
    result = wrap(payload, full_detail=full_detail, max_items=max(1, int(max_items)))
    result["metric"] = metric
    result["date"] = day
    return result


# --------------------------------------------------------------------------
# health: a date range
# --------------------------------------------------------------------------

RangeMetric = Literal[
    "summaries",
    "steps",
    "sleep",
    "hrv",
    "stress",
    "body_battery",
    "hydration",
    "vo2_max",
    "weight",
    "weight_goals",
    "wellness_activities",
]

_RANGE: dict[str, Callable[[GarminPersonalApiClient, str, str], Any]] = {
    "summaries": lambda c, s, e: c.get_daily_summaries(s, e),
    "steps": lambda c, s, e: c.get_daily_steps(s, e),
    "sleep": lambda c, s, e: c.get_daily_sleep_summaries(s, e),
    "hrv": lambda c, s, e: c.get_daily_hrv_summaries(s, e),
    "stress": lambda c, s, e: c.get_daily_stress(s, e),
    "body_battery": lambda c, s, e: c.get_daily_body_battery(s, e),
    "hydration": lambda c, s, e: c.get_daily_hydration(s, e),
    "weight": lambda c, s, e: c.get_weight_measurements(s, e),
    "weight_goals": lambda c, s, e: c.get_effective_weight_goals(s, e),
    "wellness_activities": lambda c, s, e: c.get_wellness_activity_summaries(s, e),
}


@server.tool()
def garmin_get_health_range(
    metric: RangeMetric,
    start_date: str | None = None,
    end_date: str | None = None,
    sport: list[str] | None = None,
    full_detail: bool = False,
    max_items: int = DEFAULT_MAX_ITEMS,
) -> dict[str, Any]:
    """Return one health metric across a date range, one figure per day.

    This is the tool for trends: how sleep moved over a month, whether HRV is
    drifting down, how training is landing. One call over a wide range is both
    faster and gentler on Garmin's rate limit than many single-day calls.

    Args:
        metric: Which measurement to track.
            summaries: the daily roll-up of steps, calories, intensity minutes.
            steps: step counts and goals.
            sleep: nightly duration and sleep score.
            hrv: nightly HRV average and status.
            stress: daily stress averages.
            body_battery: charge and drain per day.
            hydration: fluid intake against goal.
            vo2_max: VO2 max estimates, optionally filtered by sport.
            weight: weigh-ins and body composition.
            weight_goals: the weight goal in force.
            wellness_activities: activities Garmin detected on its own.
        start_date: First day, inclusive. Defaults to 7 days before end_date.
        end_date: Last day, inclusive. Defaults to today.
        sport: For vo2_max only, e.g. ["running"] or ["cycling"].
        full_detail: Return every sample rather than a thinned response.
        max_items: Cap on samples kept per series when thinning.
    """
    start, end = _range(start_date, end_date)

    if metric == "vo2_max":
        payload = _run(
            lambda c: c.get_daily_vo2_max(start, end, sport=sport or None)
        )
    elif metric in _RANGE:
        payload = _run(lambda c: _RANGE[metric](c, start, end))
    else:
        known = ", ".join(sorted([*_RANGE, "vo2_max"]))
        raise ToolError(f"Unknown metric {metric!r}. Choose one of: {known}.")

    result = wrap(payload, full_detail=full_detail, max_items=max(1, int(max_items)))
    result["metric"] = metric
    result["start_date"] = start
    result["end_date"] = end
    if metric == "vo2_max" and sport:
        result["sport"] = sport
    return result


# --------------------------------------------------------------------------
# profile and cycle tracking
# --------------------------------------------------------------------------

@server.tool()
def garmin_get_profile(include_heart_rate_zones: bool = True) -> dict[str, Any]:
    """Return the user's profile settings and, by default, their heart-rate zones.

    Worth calling once before interpreting other data: it carries the unit system,
    time zone and zone boundaries that give the raw numbers their meaning.

    Args:
        include_heart_rate_zones: Also fetch configured heart-rate zones.
    """
    result: dict[str, Any] = {
        "profile": wrap(_run(lambda c: c.get_user_profile_settings()), full_detail=True)["data"]
    }
    if include_heart_rate_zones:
        result["heart_rate_zones"] = wrap(
            _run(lambda c: c.get_heart_rate_zones()), full_detail=True
        )["data"]
    return result


@server.tool()
def garmin_get_menstrual_cycle(
    date: str | None = None,
    view: Literal["summary", "day"] = "summary",
) -> dict[str, Any]:
    """Return menstrual-cycle tracking data, when the user records it in Garmin.

    Args:
        date: Which day. Defaults to today.
        view: summary for the cycle overview, day for one day's detail.
    """
    day = _date(date)
    if view == "day":
        today = _date("today")
        payload = _run(lambda c: c.get_menstrual_cycle_day_view(day, today))
    else:
        payload = _run(lambda c: c.get_menstrual_cycle_summary(day))
    return {"view": view, "date": day, **wrap(payload, full_detail=True)}


# --------------------------------------------------------------------------
# escape hatch
# --------------------------------------------------------------------------

@server.tool()
def garmin_raw_request(
    path: str,
    params: dict[str, Any] | None = None,
    full_detail: bool = False,
) -> dict[str, Any]:
    """Call any Personal API path the other tools do not cover.

    A fallback for endpoints Garmin adds after this server was written. Prefer
    the purpose-built tools: they handle dates and thinning for you.

    Args:
        path: API path such as /wellness-service/wellness/daily/stress/2026-12-01.
            A path, not a full URL.
        params: Query-string parameters.
        full_detail: Return every sample rather than a thinned response.
    """
    cleaned = path.strip()
    if cleaned.startswith(("http://", "https://")):
        raise ToolError(
            "Pass a path such as /wellness-service/..., not a full URL; the host "
            "is fixed to Garmin's Personal API."
        )
    if not cleaned.startswith("/"):
        cleaned = "/" + cleaned

    payload = _run(lambda c: c.get(cleaned, params=params or None))
    result = wrap(payload, full_detail=full_detail)
    result["path"] = cleaned
    return result


def main() -> None:
    """Entry point for the `garmin-mcp` command."""
    transport = os.environ.get("GARMIN_MCP_TRANSPORT", "stdio")
    try:
        server.run(transport=transport)
    finally:
        SESSION.close()


if __name__ == "__main__":
    main()
