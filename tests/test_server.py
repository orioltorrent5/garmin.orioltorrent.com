"""Tests for the Garmin MCP server.

Nothing here touches Garmin: a fake client records the calls each tool makes,
which is what lets the coverage test below assert that all 27 SDK operations
are actually reachable through the nine tools.
"""

from __future__ import annotations

import inspect
from datetime import date, timedelta

import pytest
from garmin_personal_api import GarminPersonalApiClient
from garmin_personal_api.errors import HttpError

from garmin_mcp import server as srv
from garmin_mcp.auth import SETUP_HINT
from mcp.server.mcpserver.exceptions import ToolError


class FakeClient:
    """Stands in for GarminPersonalApiClient, recording every call."""

    def __init__(self, payload=None, fail_times: int = 0, status: int = 401):
        self.calls: list[tuple[str, tuple, dict]] = []
        self._payload = payload if payload is not None else {"ok": True}
        self._fail_times = fail_times
        self._status = status

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def recorder(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            if self._fail_times > 0:
                self._fail_times -= 1
                raise HttpError(
                    status_code=self._status,
                    method="GET",
                    url=f"https://personal.connectapi.garmin.com/{name}",
                    response_text="",
                )
            if name == "download_activity":
                return b"PK\x03\x04fake-zip-bytes"
            return self._payload

        return recorder

    @property
    def names(self) -> list[str]:
        return [c[0] for c in self.calls]


@pytest.fixture
def fake(monkeypatch):
    """Route every tool call through a FakeClient."""
    client = FakeClient()
    monkeypatch.setattr(srv.SESSION, "execute", lambda op: op(client))
    return client


# ---------------------------------------------------------------- coverage

SDK_METHODS = {
    name
    for name, member in inspect.getmembers(GarminPersonalApiClient, inspect.isfunction)
    if not name.startswith("_") and name not in {"close", "update_bearer_token"}
}


def test_every_sdk_operation_is_reachable(monkeypatch, tmp_path):
    """All 27 Garmin operations must be callable through the nine tools."""
    client = FakeClient()
    monkeypatch.setattr(srv.SESSION, "execute", lambda op: op(client))

    srv.garmin_search_activities()
    srv.garmin_get_activity("1", include_workouts=True)
    srv.garmin_get_activity_types()
    srv.garmin_download_activity("1", output_path=str(tmp_path / "a.zip"))
    for metric in srv._DAILY:
        srv.garmin_get_daily_health(metric)
    for metric in [*srv._RANGE, "vo2_max"]:
        srv.garmin_get_health_range(metric)
    srv.garmin_get_profile(include_heart_rate_zones=True)
    srv.garmin_get_menstrual_cycle(view="summary")
    srv.garmin_get_menstrual_cycle(view="day")
    srv.garmin_raw_request("/some/path")

    missing = SDK_METHODS - set(client.names)
    assert not missing, f"SDK operations unreachable through any tool: {sorted(missing)}"


def test_server_exposes_nine_tools():
    import asyncio

    tools = asyncio.run(srv.server.list_tools())
    assert len(tools) == 9
    assert all(t.description for t in tools), "every tool needs a description"


# ------------------------------------------------------------------- dates

def test_range_defaults_to_last_seven_days(fake):
    srv.garmin_get_health_range("steps")
    _, args, _ = fake.calls[0]
    start, end = args
    assert end == date.today().isoformat()
    assert start == (date.today() - timedelta(days=6)).isoformat()


def test_daily_health_defaults_to_today(fake):
    out = srv.garmin_get_daily_health("sleep")
    assert out["date"] == date.today().isoformat()
    assert fake.names == ["get_daily_sleep"]


def test_relative_dates_are_resolved(fake):
    srv.garmin_get_health_range("stress", start_date="-30d", end_date="yesterday")
    _, args, _ = fake.calls[0]
    assert args[0] == (date.today() - timedelta(days=30)).isoformat()
    assert args[1] == (date.today() - timedelta(days=1)).isoformat()


def test_summary_metric_maps_single_day_to_a_range(fake):
    srv.garmin_get_daily_health("summary", date="2026-05-05")
    name, args, _ = fake.calls[0]
    assert name == "get_daily_summaries"
    assert args == ("2026-05-05", "2026-05-05")


def test_backwards_range_is_rejected(fake):
    with pytest.raises(ToolError, match="after end_date"):
        srv.garmin_get_health_range("steps", start_date="2026-05-01", end_date="2026-04-01")


# ------------------------------------------------------------------ limits

def test_limit_is_clamped(fake):
    srv.garmin_search_activities(limit=5000)
    assert fake.calls[0][2]["limit"] == 100
    srv.garmin_search_activities(limit=0)
    assert fake.calls[1][2]["limit"] == 1


def test_long_series_are_downsampled(monkeypatch):
    client = FakeClient(payload={"values": list(range(500))})
    monkeypatch.setattr(srv.SESSION, "execute", lambda op: op(client))

    thinned = srv.garmin_get_daily_health("heart_rate", max_items=10)
    assert len(thinned["data"]["values"]) == 10
    assert "_downsampled" in thinned

    full = srv.garmin_get_daily_health("heart_rate", full_detail=True)
    assert len(full["data"]["values"]) == 500
    assert "_downsampled" not in full


# ------------------------------------------------------------------ errors

def test_expired_token_is_retried_once(monkeypatch):
    """A 401 mid-session must mint a fresh token and retry, not surface an error."""
    client = FakeClient(fail_times=1, status=401)
    rebuilt: list[bool] = []

    def fake_build(*, force_refresh):
        rebuilt.append(force_refresh)
        return client

    session = srv.GarminSession()
    monkeypatch.setattr(session, "_build_client", fake_build)
    result = session.execute(lambda c: c.get_daily_sleep("2026-01-01"))

    assert result == {"ok": True}
    assert rebuilt == [False, True], "should build once, then force-refresh once"


def test_non_401_errors_are_not_retried(monkeypatch):
    client = FakeClient(fail_times=5, status=500)
    session = srv.GarminSession()
    monkeypatch.setattr(session, "_build_client", lambda *, force_refresh: client)
    with pytest.raises(HttpError):
        session.execute(lambda c: c.get_daily_sleep("2026-01-01"))
    assert len(client.calls) == 1


@pytest.mark.parametrize(
    "status,expected",
    [
        (401, "expired"),
        (403, "expired"),
        (404, "no such record"),
        (429, "rate limiting"),
        (503, "failing"),
    ],
)
def test_http_errors_become_actionable_messages(status, expected):
    exc = HttpError(status_code=status, method="GET", url="https://x/y", response_text="")
    assert expected in srv._describe(exc).lower()


def test_missing_key_surfaces_setup_instructions(monkeypatch):
    def boom(op):
        raise srv.GarminAuthError(SETUP_HINT)

    monkeypatch.setattr(srv.SESSION, "execute", boom)
    with pytest.raises(ToolError, match="personalApiToken"):
        srv.garmin_get_profile()


# ------------------------------------------------------------------- misc

def test_raw_request_rejects_full_urls(fake):
    with pytest.raises(ToolError, match="not a full URL"):
        srv.garmin_raw_request("https://personal.connectapi.garmin.com/x")


def test_raw_request_normalises_leading_slash(fake):
    out = srv.garmin_raw_request("wellness/x")
    assert out["path"] == "/wellness/x"


def test_download_writes_file_and_returns_path(fake, tmp_path):
    out = srv.garmin_download_activity("42", output_path=str(tmp_path))
    written = tmp_path / "garmin-activity-42.zip"
    assert written.exists()
    assert out["path"] == str(written.resolve())
    assert out["bytes"] == len(b"PK\x03\x04fake-zip-bytes")


def test_vo2_max_passes_sport_filter(fake):
    srv.garmin_get_health_range("vo2_max", sport=["running"])
    name, _, kwargs = fake.calls[0]
    assert name == "get_daily_vo2_max"
    assert kwargs["sport"] == ["running"]


# ------------------------------------------------- error visibility contract

@pytest.mark.parametrize(
    "call",
    [
        lambda: srv.garmin_get_daily_health("sleep", date="last tuesday"),
        lambda: srv.garmin_get_daily_health("not_a_metric"),
        lambda: srv.garmin_get_health_range("steps", start_date="2026-05-01", end_date="2026-04-01"),
        lambda: srv.garmin_raw_request("https://personal.connectapi.garmin.com/x"),
    ],
)
def test_anticipated_failures_raise_tool_error(fake, call):
    """Anything but ToolError makes the SDK hide our message behind a generic crash.

    The SDK only forwards the text of a ToolError to the model; every other
    exception is reported as "Error executing tool <name>". Setup instructions,
    rate-limit guidance and expired-key advice are useless if they never arrive,
    so each anticipated failure must raise ToolError specifically.
    """
    with pytest.raises(ToolError):
        call()


def test_garmin_failures_keep_their_guidance(monkeypatch):
    """A Garmin HTTP failure must reach the model as readable advice."""
    def boom(op):
        raise HttpError(status_code=429, method="GET", url="https://x", response_text="")

    monkeypatch.setattr(srv.SESSION, "execute", boom)
    with pytest.raises(ToolError, match="rate limiting"):
        srv.garmin_get_profile()


# ------------------------------------------------------------ key hygiene

@pytest.mark.parametrize(
    "raw",
    [
        "\ufeffABC123",          # PowerShell 5.1 -Encoding utf8, or Notepad
        "ABC123\n",              # trailing newline from an editor
        "  ABC123  ",            # stray whitespace from a copy-paste
        "\ufeff  ABC123\r\n",    # all three at once, Windows line ending
    ],
)
def test_key_is_cleaned_before_use(raw):
    """A BOM or stray whitespace must not reach Garmin's Authorization header.

    The header is latin-1, so a leading BOM raises UnicodeEncodeError deep in
    the HTTP layer with a message that never mentions the key file.
    """
    from garmin_mcp.auth import _clean_key

    cleaned = _clean_key(raw)
    assert cleaned == "ABC123"
    cleaned.encode("latin-1")  # must not raise


def test_blank_key_reports_setup_instructions():
    from garmin_mcp.auth import GarminAuthError, _clean_key

    with pytest.raises(GarminAuthError, match="personalApiToken"):
        _clean_key("\ufeff  \n")
