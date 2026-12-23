"""Reach a host named by a stranger without reaching our own network."""
from __future__ import annotations

import ipaddress
import socket

import httpx


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if ip.version == 6:
        if ip.ipv4_mapped:
            return _public(str(ip.ipv4_mapped))
        if ip.sixtofour or ip.teredo or ip in ipaddress.ip_network("64:ff9b::/96"):
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_link_local)


def pin_public_address(url: httpx.URL) -> tuple[httpx.URL, dict[str, str], dict[str, str]]:
    """Return (url, headers, extensions) that connect to the address checked here, so DNS cannot change it afterwards.

    TLS still verifies the original host name. Raises ValueError when any resolved address is not public.
    Send the request with trust_env=False and follow_redirects=False.
    """
    try:
        results = socket.getaddrinfo(url.host, url.port or 443, type=socket.SOCK_STREAM)
    except OSError:
        raise ValueError("Host does not resolve") from None
    if not results or not all(_public(row[4][0]) for row in results):
        raise ValueError("Host is not on the public internet")
    return (
        url.copy_with(host=results[0][4][0]),
        {"Host": url.netloc.decode("ascii")},
        {"sni_hostname": url.raw_host.decode("ascii")},
    )
