"""Pages and documents named by strangers are read from the address that was checked, and from no other."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from tripwright.platform.oauth_clients import fetch_client_document
from tripwright.providers.pages import PageReader, PageUnavailable

UNREACHABLE, REACHABLE = "2606:4700::1", "104.18.0.1"


@pytest.fixture
def names(monkeypatch):
    """What each host name resolves to; asking again gives the next answer, as a hostile name server would."""
    answers: dict[str, list[list[str]]] = {}

    def lookup(host, port, *args, **kwargs):
        turns = answers[host]
        return [(0, 0, 0, "", (address, port)) for address in (turns.pop(0) if len(turns) > 1 else turns[0])]

    monkeypatch.setattr("socket.getaddrinfo", lookup)
    return answers


@pytest.fixture
def wire(monkeypatch):
    """Every address something was sent to, with the name it was sent for."""
    sent = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append((request.url.host, request.headers["host"], request.extensions.get("sni_hostname")))
        if request.url.host == UNREACHABLE:
            raise httpx.ConnectError("no route", request=request)
        if request.url.path == "/moved":
            return httpx.Response(302, headers={"location": "https://inside.example.org/"})
        if request.url.path == "/client.json":
            return httpx.Response(200, stream=httpx.ByteStream(b'{"client_id": "x"}'))
        return httpx.Response(200, headers={"content-type": "text/plain"}, text="Open 10:00-18:00")

    monkeypatch.setattr("httpx.HTTPTransport.handle_request", lambda self, request: answer(request))
    sent_by_reader = httpx.MockTransport(answer)
    return sent, sent_by_reader


def read(url: str, transport: httpx.MockTransport) -> str:
    async def run() -> str:
        async with httpx.AsyncClient(transport=transport) as client:
            return await PageReader(client=client).text(url)
    return asyncio.run(run())


def test_the_next_checked_address_is_tried_when_one_cannot_be_reached(names, wire):
    sent, transport = wire
    names["museum.example.org"] = [[UNREACHABLE, REACHABLE]]
    assert "10:00" in read("https://museum.example.org/hours", transport)
    assert fetch_client_document("https://museum.example.org/client.json")[0] == {"client_id": "x"}
    assert sent == [(UNREACHABLE, "museum.example.org", "museum.example.org"), (REACHABLE, "museum.example.org", "museum.example.org")] * 2


def test_a_name_that_changes_after_the_check_does_not_change_where_we_connect(names, wire):
    sent, transport = wire
    names["museum.example.org"] = [[REACHABLE], ["127.0.0.1"]]
    read("https://museum.example.org/hours", transport)
    assert [host for host, *_ in sent] == [REACHABLE]


def test_a_redirect_into_our_own_network_is_refused(names, wire):
    sent, transport = wire
    names["museum.example.org"], names["inside.example.org"] = [[REACHABLE]], [["10.0.0.8"]]
    with pytest.raises(PageUnavailable, match="not a public address"):
        read("https://museum.example.org/moved", transport)
    assert [host for host, *_ in sent] == [REACHABLE]


def test_a_host_nobody_can_reach_is_said_to_be_unavailable(names, wire):
    _, transport = wire
    names["museum.example.org"] = [[UNREACHABLE]]
    with pytest.raises(PageUnavailable, match="ConnectError"):
        read("https://museum.example.org/hours", transport)
    with pytest.raises(ValueError, match="unavailable"):
        fetch_client_document("https://museum.example.org/client.json")
