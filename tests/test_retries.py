"""max_retries: what is tried again, how long it waits, and that off means off. No live API."""

from __future__ import annotations

import httpx
import pytest

from datalegion import (
    AsyncDataLegion,
    DataLegion,
    DataLegionError,
    RateLimitError,
    ServerError,
    _client,
)

OK = {"status": "ok"}


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Sleeps recorded, never slept; the clock moves by each one."""
    slept: list[float] = []
    now = [1000.0]
    monkeypatch.setattr(_client.time, "monotonic", lambda: now[0])

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    async def asleep(seconds: float) -> None:
        sleep(seconds)

    monkeypatch.setattr(_client.time, "sleep", sleep)
    monkeypatch.setattr(_client.asyncio, "sleep", asleep)
    return slept


def _answers(*steps: int | str, retry_after: str | None = None):
    """A transport giving each status in turn ("refused" raises a ConnectError); counts calls."""
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        step = steps[min(len(calls), len(steps) - 1)]
        calls.append(1)
        if step == "refused":
            raise httpx.ConnectError("Connection refused", request=request)
        headers = {"Retry-After": retry_after} if retry_after else {}
        return httpx.Response(
            int(step), json=OK if step == 200 else {"error": "x"}, headers=headers
        )

    return handler, calls


def _client_for(handler, **options) -> DataLegion:
    return DataLegion(
        api_key="legion_test",
        httpx_client=httpx.Client(transport=httpx.MockTransport(handler)),
        **options,
    )


@pytest.mark.parametrize("first", [429, 503, "refused"])
def test_off_by_default_nothing_is_tried_again(first, waits) -> None:
    handler, calls = _answers(first, 200)
    with pytest.raises((RateLimitError, ServerError, httpx.ConnectError)):
        _client_for(handler).health()
    assert (len(calls), waits) == (1, [])


@pytest.mark.parametrize("first", [429, 503, "refused"])
def test_a_429_a_503_and_a_refused_connection_are_tried_again(first, waits) -> None:
    handler, calls = _answers(first, first, 200)
    assert _client_for(handler, max_retries=2).health().status == "ok"
    assert (len(calls), waits) == (3, [1.0, 2.0])


@pytest.mark.parametrize("status", [500, 502, 504, 408, 402, 400])
def test_an_answer_that_may_have_been_charged_is_final(status, waits) -> None:
    handler, calls = _answers(status, 200)
    with pytest.raises(DataLegionError):
        _client_for(handler, max_retries=2).health()
    assert (len(calls), waits) == (1, [])


def test_a_timeout_is_final(waits) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(httpx.ReadTimeout):
        _client_for(handler, max_retries=2).health()
    assert len(calls) == 1


def test_it_waits_as_retry_after_asks_and_gives_up_after_max_retries(waits) -> None:
    handler, calls = _answers(429, retry_after="7")
    with pytest.raises(RateLimitError):
        _client_for(handler, max_retries=2).health()
    assert (len(calls), waits) == (3, [7.0, 7.0])


def test_a_wait_past_the_timeout_raises_at_once(waits) -> None:
    """A 429 asking for 42 seconds, with a 10-second timeout: the error within 10."""
    handler, calls = _answers(429, 200, retry_after="42")
    with pytest.raises(RateLimitError):
        _client_for(handler, max_retries=2, timeout=10).health()
    assert (len(calls), waits) == (1, [])


def test_a_wait_over_a_minute_raises_at_once(waits) -> None:
    """Our limits can run by the month."""
    handler, calls = _answers(429, 200, retry_after="3600")
    with pytest.raises(RateLimitError):
        _client_for(handler, max_retries=2, timeout=7200).health()
    assert (len(calls), waits) == (1, [])


def test_the_waits_together_stay_inside_the_timeout(waits) -> None:
    handler, _ = _answers(503, retry_after="6")
    with pytest.raises(ServerError):
        _client_for(handler, max_retries=5, timeout=20).health()
    assert waits == [6.0, 6.0, 6.0]


async def test_the_async_client_tries_again_too(waits) -> None:
    handler, calls = _answers("refused", 429, 200)
    client = AsyncDataLegion(
        api_key="legion_test",
        httpx_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        max_retries=2,
    )
    assert (await client.health()).status == "ok"
    assert (len(calls), waits) == (3, [1.0, 2.0])


def test_a_negative_retry_after_waits_nothing(waits) -> None:
    handler, calls = _answers(429, 200, retry_after="-5")
    assert _client_for(handler, max_retries=2).health().status == "ok"
    assert (len(calls), waits) == (2, [0.0])
