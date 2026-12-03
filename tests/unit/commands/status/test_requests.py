"""Tests for the bounded requests behind the status views."""

from __future__ import annotations

import asyncio
import gc
import warnings
from typing import TYPE_CHECKING

import httpx
import pytest

from nd.commands.status.job_detail import fetch_detail_extras
from nd.commands.status.usage import fetch_usage_stats
from nd.constants import USAGE_STATS_CONCURRENCY
from tests.builders import alloc_stub, running_task_states
from tests.helpers import NOMAD_TEST_ADDR, run_with_client

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import respx

    from nd.nomad import NomadClient
    from nd.nomad.models.allocation import AllocListStub


def _fetch_details(client: NomadClient, allocs: list[AllocListStub]) -> Awaitable[object]:
    return fetch_detail_extras(client, allocs=allocs, log_lines=5)


def _fetch_usage(client: NomadClient, allocs: list[AllocListStub]) -> Awaitable[object]:
    return fetch_usage_stats(client, allocs=allocs, nodes=[])


_each_fetch = pytest.mark.parametrize(
    "fetch",
    [pytest.param(_fetch_details, id="details"), pytest.param(_fetch_usage, id="usage")],
)


def _allocs_over_limit() -> list[AllocListStub]:
    return [
        alloc_stub(f"a{number}", task_states=running_task_states("web"))
        for number in range(USAGE_STATS_CONCURRENCY + 1)
    ]


# The mock router does not record a request that is cancelled before its answer
@pytest.mark.httpx2(assert_all_called=False)
@_each_fetch
def test_cancel_leaves_no_unawaited_request(
    httpx2_mock: respx.Router,
    fetch: Callable[[NomadClient, list[AllocListStub]], Awaitable[object]],
) -> None:
    """Verify Ctrl-C while requests wait for their turn prints no coroutine warning."""

    # Given more requests than may run at once, none of which is ever answered
    async def cancel_when_full(client: NomadClient) -> None:
        started = 0
        limit_reached = asyncio.Event()

        async def never_answer(_request: httpx.Request) -> httpx.Response:
            nonlocal started
            started += 1
            if started == USAGE_STATS_CONCURRENCY:
                limit_reached.set()
            return await asyncio.Future()

        httpx2_mock.route(url__startswith=NOMAD_TEST_ADDR).mock(side_effect=never_answer)
        fetching = asyncio.ensure_future(fetch(client, _allocs_over_limit()))
        await limit_reached.wait()

        # When cancelling the fetch
        fetching.cancel()
        with pytest.raises(asyncio.CancelledError):
            await fetching

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        run_with_client(cancel_when_full)
        # An unawaited coroutine warns only when it is collected
        gc.collect()

    # Then no request coroutine was created and left behind
    assert [str(warning.message) for warning in caught] == []


@_each_fetch
def test_fetch_shares_one_request_limit(
    httpx2_mock: respx.Router,
    fetch: Callable[[NomadClient, list[AllocListStub]], Awaitable[object]],
) -> None:
    """Verify all kinds of request of one fetch count against the same limit."""
    # Given more requests of each kind than may run at once
    in_flight = 0
    most_in_flight = 0

    async def answer_later(_request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, most_in_flight
        in_flight += 1
        most_in_flight = max(most_in_flight, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return httpx.Response(500)

    httpx2_mock.route(url__startswith=NOMAD_TEST_ADDR).mock(side_effect=answer_later)

    # When fetching
    run_with_client(lambda client: fetch(client, _allocs_over_limit()))

    # Then the limit was reached and never passed
    assert most_in_flight == USAGE_STATS_CONCURRENCY
