"""The license client retries connect failures over IPv4."""

from __future__ import annotations

import asyncio

import httpx

from services.license_service import _IPv4FallbackTransport


class _Fake:
    def __init__(self, name):
        self.name = name

    async def handle_async_request(self, request):
        if self.name == "default":
            raise httpx.ConnectError("no IPv6 route")
        return httpx.Response(200, request=request)


def test_connect_failure_falls_back_to_ipv4():
    transport = _IPv4FallbackTransport()
    transport._default = _Fake("default")
    transport._ipv4 = _Fake("ipv4")

    response = asyncio.run(
        transport.handle_async_request(httpx.Request("GET", "https://x/catalog"))
    )

    assert response.status_code == 200
    assert transport._default.name == "default"


def test_ipv4_retry_is_not_used_for_read_timeouts():
    """A read timeout may mean the POST was processed; never retry it."""
    transport = _IPv4FallbackTransport()

    class ReadTimeout:
        async def handle_async_request(self, request):
            raise httpx.ReadTimeout("slow", request=request)

    class ShouldNotRun:
        async def handle_async_request(self, request):
            raise AssertionError("IPv4 retry must not run on a read timeout")

    transport._default = ReadTimeout()
    transport._ipv4 = ShouldNotRun()

    try:
        asyncio.run(
            transport.handle_async_request(
                httpx.Request("POST", "https://x/checkout")
            )
        )
    except httpx.ReadTimeout:
        pass
    else:  # pragma: no cover
        raise AssertionError("ReadTimeout must propagate")
