"""Reach a host named by a stranger without reaching our own network."""
from __future__ import annotations

import ipaddress
import socket
from typing import NamedTuple

import httpx


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.version == 6:
        if ip.ipv4_mapped:
            return _public(str(ip.ipv4_mapped))
        if ip.sixtofour or ip.teredo or ip in ipaddress.ip_network("64:ff9b::/96"):
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_link_local)


class Pinned(NamedTuple):
    """What to give httpx to reach one checked address. TLS still verifies the original host name."""

    url: httpx.URL
    headers: dict[str, str]
    extensions: dict[str, str]


NO_ANSWER = (httpx.ConnectError, httpx.ConnectTimeout)  # nothing was sent, so the next address may be tried


def pin_public_address(url: httpx.URL) -> list[Pinned]:
    """The addresses of a host, checked here and connected to directly, so DNS cannot change them afterwards.

    Try them in order: the first may be of a kind this machine cannot reach, such as IPv6. Raises ValueError when the
    host does not resolve or any of its addresses is not public. Follow redirects yourself, checking each one.
    """
    try:
        results = socket.getaddrinfo(url.host, url.port or {"http": 80}.get(url.scheme, 443), type=socket.SOCK_STREAM)
    except OSError:
        raise ValueError("Host does not resolve") from None
    addresses = list(dict.fromkeys(row[4][0] for row in results))
    if not addresses or not all(map(_public, addresses)):
        raise ValueError("Host is not on the public internet")
    headers, extensions = {"Host": url.netloc.decode("ascii")}, {"sni_hostname": url.raw_host.decode("ascii")}
    return [Pinned(url.copy_with(host=address), dict(headers), extensions) for address in addresses]
