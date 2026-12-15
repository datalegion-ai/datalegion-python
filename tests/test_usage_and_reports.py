"""credits.usage and utility.report_status: what they send and read. No live API."""

from __future__ import annotations

import datetime as dt

import httpx
import pytest

from datalegion import AsyncDataLegion, DataLegion, NotFoundError

USAGE = {
    "summary": {
        "total_requests": 12,
        "total_credits_used": 9,
        "by_endpoint": {"/person/enrich": 12},
        "by_status_code": {"200": 9, "404": 3},
    },
    "period": {"start_date": "2026-11-01", "end_date": "2026-11-30"},
}
REPORT = {
    "report_id": 7,
    "status": "received",
    "subject_type": "person",
    "legion_id": "abc",
    "issue_type": "wrong_value",
    "issue_level": "field",
    "field": "job_title",
    "created_at": "2026-11-02T10:00:00Z",
}


def _transport(seen: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/credits/usage":
            return httpx.Response(200, json=USAGE)
        if request.url.path == "/utility/report/7":
            return httpx.Response(200, json=REPORT)
        return httpx.Response(404, json={"error": "not_found", "message": "Report not found"})

    return httpx.MockTransport(handler)


def test_usage_sends_only_the_dates_given_and_reads_the_summary() -> None:
    seen: list[httpx.Request] = []
    client = DataLegion(
        api_key="legion_test", httpx_client=httpx.Client(transport=_transport(seen))
    )
    usage = client.credits.usage(start_date="2026-11-01")
    assert dict(seen[0].url.params) == {"start_date": "2026-11-01"}
    assert (usage.summary.total_credits_used, usage.period.end_date) == (9, "2026-11-30")
    client.credits.usage()
    assert dict(seen[1].url.params) == {}


def test_report_status_reads_the_report_and_another_teams_is_not_found() -> None:
    seen: list[httpx.Request] = []
    client = DataLegion(
        api_key="legion_test", httpx_client=httpx.Client(transport=_transport(seen))
    )
    assert client.utility.report_status(7).status == "received"
    with pytest.raises(NotFoundError):
        client.utility.report_status(8)
    assert [r.method for r in seen] == ["GET", "GET"]


async def test_the_async_client_has_both() -> None:
    seen: list[httpx.Request] = []
    client = AsyncDataLegion(
        api_key="legion_test", httpx_client=httpx.AsyncClient(transport=_transport(seen))
    )
    assert (await client.credits.usage(end_date="2026-11-30")).summary.total_requests == 12
    assert (await client.utility.report_status(7)).field == "job_title"
    assert dict(seen[0].url.params) == {"end_date": "2026-11-30"}


def test_usage_takes_dates_as_dates_too() -> None:
    seen: list[httpx.Request] = []
    client = DataLegion(
        api_key="legion_test", httpx_client=httpx.Client(transport=_transport(seen))
    )
    client.credits.usage(start_date=dt.date(2026, 11, 1), end_date="2026-11-30")
    assert dict(seen[0].url.params) == {"start_date": "2026-11-01", "end_date": "2026-11-30"}
