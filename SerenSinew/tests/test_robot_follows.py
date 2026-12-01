"""SomaRobot.move_to: following a robot to a new address (a new DHCP lease) with the same client and token."""
from __future__ import annotations

import asyncio

import httpx

from seren_sinew.soma.client import SomaRobot


def test_a_robot_client_follows_its_robot_to_a_new_address():
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.url.path, request.headers.get("X-StackChan-Token")))
        return httpx.Response(200, json={"ok": True, "firmware": "x"})

    async def go():
        r = SomaRobot("http://192.168.0.201:8080/", "tok", transport=httpx.MockTransport(answer))
        assert r.url == "http://192.168.0.201:8080"
        await r.status()
        assert r.move_to("http://192.168.0.154:8080") is True
        assert r.move_to("http://192.168.0.154:8080/") is False       # already there
        await r.status()
        assert r.url == "http://192.168.0.154:8080"
        await r.aclose()
    asyncio.run(go())
    assert seen == [("192.168.0.201", "/api/status", "tok"), ("192.168.0.154", "/api/status", "tok")]


def test_a_body_through_somas_pass_through_carries_somas_bearer_and_no_robot_token():
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.url.port, request.url.path, request.headers.get("Authorization"),
                     request.headers.get("X-StackChan-Token")))
        return httpx.Response(200, json={"ok": True, "firmware": "x"})

    async def go():
        r = SomaRobot.via_soma("http://nuc:7480/", "soma-bearer", "beta", transport=httpx.MockTransport(answer))
        await r.status()
        await r.aclose()
    asyncio.run(go())
    assert seen == [("nuc", 7480, "/robots/beta/api/status", "Bearer soma-bearer", None)]
