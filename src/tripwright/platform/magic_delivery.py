"""Delivery adapters for short-lived sign-in links. Never log messages or recipients."""
from __future__ import annotations

import hashlib
import ipaddress
import os
import smtplib
import socket
import ssl
import stat
import threading
import time
from collections import deque
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Protocol

import httpx


class MagicDeliveryPort(Protocol):
    def deliver(self, email: str, magic_url: str, token: str, *, expires_in_seconds: int) -> dict[str, Any]: ...


def mask_email(email: str) -> str:
    local, _, domain = email.strip().partition("@")
    return f"{local[:1]}***@{domain}" if local and domain else "***"


def _digest(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def hash_recipient(email: str) -> str:
    return _digest(email)[:8]


class StagingInboxDelivery:
    def __init__(self):
        self._lock = threading.Lock()
        self._messages = deque(maxlen=50)

    def deliver(self, email, magic_url, token, *, expires_in_seconds):
        receipt = dict(delivered=True, channel="staging_inbox", recipient_hash=hash_recipient(email),
                       magic_url=magic_url)
        with self._lock:
            # The short display hash is insufficient for selecting a recipient.
            self._messages.append((_digest(email), time.monotonic() + expires_in_seconds,
                                   dict(receipt, token=token)))
        return receipt

    def pop_latest_for(self, email: str) -> dict[str, Any] | None:
        key = _digest(email)
        with self._lock:
            for index in reversed(range(len(self._messages))):
                recipient, expires, message = self._messages[index]
                if recipient == key:
                    del self._messages[index]
                    if time.monotonic() < expires:
                        return message
        return None


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if ip.version == 6:
        if ip.ipv4_mapped:
            return _public(str(ip.ipv4_mapped))
        if ip.sixtofour or ip.teredo or ip in ipaddress.ip_network("64:ff9b::/96"):
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_link_local)


class WebhookMagicDelivery:
    def __init__(self, webhook_url: str, bearer_token: str | None = None, *, allow_private_for_test=False):
        self._url = httpx.URL(webhook_url)
        self._bearer = bearer_token
        self._test = allow_private_for_test
        if (not self._url.host or self._url.userinfo or self._url.fragment
                or self._url.scheme not in (("https", "http") if self._test else ("https",))):
            raise ValueError("Invalid delivery endpoint")

    def deliver(self, email, magic_url, token, *, expires_in_seconds):
        target = self._url
        headers = {"Host": target.netloc.decode("ascii")}
        if self._bearer:
            headers["Authorization"] = f"Bearer {self._bearer}"
        try:
            if not self._test:
                # Pin the checked IP for the socket. Keep the original SNI and Host for TLS.
                results = socket.getaddrinfo(target.host, target.port or 443, type=socket.SOCK_STREAM)
                if not results or not all(_public(row[4][0]) for row in results):
                    raise ValueError("Unsafe delivery address")
                target = target.copy_with(host=results[0][4][0])
            with httpx.Client(timeout=8, trust_env=False, follow_redirects=False) as client:
                response = client.post(
                    target, headers=headers, extensions={"sni_hostname": self._url.raw_host.decode("ascii")},
                    json=dict(email=email, magic_url=magic_url, token=token, expires_in_seconds=expires_in_seconds),
                )
                response.raise_for_status()
        except ValueError:
            raise ValueError("Unsafe delivery address") from None
        except Exception:
            raise RuntimeError("Webhook delivery failed") from None
        return dict(delivered=True, channel="webhook", recipient_hash=hash_recipient(email))


class SmtpMagicDelivery:
    def __init__(self, host, port, username, password: str | Path | None = None, sender: str = "",
                 use_tls=True, *, password_file: Path | None = None):
        self.host, self.port, self.username = host, port, username
        self.sender, self.use_tls = sender, use_tls
        path = password_file or (password if isinstance(password, Path) else None)
        if path:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "r") as stream:
                mode = os.fstat(stream.fileno()).st_mode
                if not stat.S_ISREG(mode) or stat.S_IMODE(mode) != 0o600:
                    raise ValueError("SMTP password file must be a regular 0600 file")
                password = stream.read().strip()
        self._password = password

    def deliver(self, email, magic_url, token, *, expires_in_seconds):
        try:
            message = EmailMessage()
            message["From"], message["To"] = self.sender, email
            message["Subject"] = "Sign in to TripWright"
            message.set_content(f"Sign in within {expires_in_seconds} seconds:\n{magic_url}\n\nCode: {token}")
            with smtplib.SMTP(self.host, self.port, timeout=10) as smtp:
                if self.use_tls:
                    smtp.starttls(context=ssl.create_default_context())
                if self.username:
                    smtp.login(self.username, self._password)
                smtp.send_message(message)
        except Exception:
            raise RuntimeError("SMTP delivery failed") from None
        return dict(delivered=True, channel="smtp", recipient_hash=hash_recipient(email))
