"""Independent model API routing for TripWright's own backend.

The router deliberately does not depend on any private harness. Official cloud traffic first uses
Claude Platform credits, then falls back to the isolated GCP Vertex project; self-hosted users can
register OpenAI-compatible providers or pass a request-scoped BYOK key.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import os
import socket
import sqlite3
import threading
import secrets
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import quote, urlparse

import httpx

Tier = Literal["fast", "reasoning", "multimodal"]

HAIKU_MAX_INPUT_TOKENS = 85_000
haiku_max_input_tokens = HAIKU_MAX_INPUT_TOKENS
CLAUDE_HAIKU_MODEL = "claude-haiku-5-5"
CLAUDE_SONNET_MODEL = "claude-sonnet-5-6"
CLAUDE_OPUS_MODEL = "claude-opus-5-6"
VERTEX_FAST_MODEL = "gemini-3.1-flash-lite"
VERTEX_REASONING_MODEL = "gemini-3.8-flash"  # gemini-4-hydrogen costs the same, but answered 2 of 15 calls in December 2026
VERTEX_MULTIMODAL_MODEL = "gemini-3.1-flash-lite"
DEFAULT_SITE_DAILY_LIMIT_USD = 2.00
BYOK_GUIDANCE = "请改用免费 `/mcp` 通道或自带 BYOK Key"

# USD per million input and output tokens. Claude prices are the list prices of December 2026
# (platform.claude.com/docs/en/about-claude/pricing); Haiku's hold for prompts up to 100,000 tokens, which
# HAIKU_MAX_INPUT_TOKENS keeps to. Gemini prices are those of the global endpoint in December 2026, thinking included in the
# output (cloud.google.com/vertex-ai/generative-ai/pricing). The last one is a placeholder. Deployments can replace them.
DEFAULT_MODEL_PRICING = {
    CLAUDE_HAIKU_MODEL: (0.10, 0.50),
    CLAUDE_SONNET_MODEL: (2.00, 10.00),
    CLAUDE_OPUS_MODEL: (4.00, 20.00),
    VERTEX_FAST_MODEL: (0.25, 1.50),
    VERTEX_REASONING_MODEL: (1.50, 7.50),  # from 2027-01-01; half of it until then
    "openai-compatible": (0.50, 2.00),
}
# A cached input token costs this share of the input price; every other model takes a tenth.
CACHE_READ_SHARE = {CLAUDE_SONNET_MODEL: 0.05, CLAUDE_OPUS_MODEL: 0.05}


def _redact(text: str, secrets: list[str | None]) -> str:
    out = text
    variants: list[str] = []
    for secret in secrets:
        if not secret:
            continue
        for cand in (secret, secret.strip(), quote(secret, safe=""), quote(secret.strip(), safe="")):
            if cand and cand not in variants:
                variants.append(cand)
    variants.sort(key=len, reverse=True)
    for secret in variants:
        out = out.replace(secret, "***redacted***")
    return out


def _is_anthropic_billing_exhausted(status_code: int, body: str) -> bool:
    if status_code == 402:
        return True
    if status_code == 400:
        low = body.lower()
        return any(tok in low for tok in ("credit balance", "too low", "billing", "insufficient", "quota"))
    return False


class ProviderError(RuntimeError):
    def __init__(self, provider: str, message: str, *, status_code: int | None = None, retryable: bool = False, secrets: list[str | None] | None = None):
        self.provider = provider
        self.status_code = status_code
        self.retryable = retryable
        safe = _redact(message, secrets or [])
        super().__init__(f"{provider}: {safe}")


class ProviderUnavailable(ProviderError):
    pass


class AnswerLost(ProviderUnavailable):
    """The request was sent and no readable answer came back. The vendor may still charge for it."""


class HaikuInputLimitError(ValueError):
    def __init__(self, input_tokens: int):
        self.input_tokens = input_tokens
        super().__init__(f"Claude Haiku input {input_tokens} tokens exceeds hard limit {HAIKU_MAX_INPUT_TOKENS}")


class BudgetExceededError(RuntimeError):
    def __init__(self, *, kind: str, user_id: str, limit: float | int, current: float | int, unit: str):
        self.kind = kind
        self.user_id = user_id
        self.limit = limit
        self.current = current
        self.unit = unit
        self.guidance = BYOK_GUIDANCE
        super().__init__(f"Budget exceeded ({kind}): current {current:.4f} {unit}, limit {limit:.4f} {unit}. {BYOK_GUIDANCE}")

    def details(self) -> dict[str, Any]:
        return {
            "error": "budget_exceeded",
            "kind": self.kind,
            "limit": self.limit,
            "current": self.current,
            "unit": self.unit,
            "guidance": self.guidance,
        }


_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")


def _is_disallowed_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NETWORK:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_disallowed_ip(ip.ipv4_mapped)
    return False


def _validate_byok_base_url(base_url: str, *, allow_private: bool = False) -> str:
    cleaned = base_url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise ValueError("BYOK base_url must be a valid http(s) URL with a host")
    if not allow_private:
        if parsed.scheme != "https":
            raise ValueError("BYOK base_url must use https for public endpoints")
        host = parsed.hostname.lower().rstrip(".")
        if host in {"localhost", "metadata.google.internal", "metadata"} or host.endswith(".local") or host.endswith(".internal"):
            raise ValueError("BYOK base_url must not target private or metadata hosts")
        ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            try:
                packed = socket.inet_aton(host)
                ip = ipaddress.IPv4Address(packed)
            except OSError:
                ip = None
        if ip is not None:
            if _is_disallowed_ip(ip):
                raise ValueError("BYOK base_url must not target private or loopback IP addresses")
        else:
            try:
                infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            except OSError:
                infos = []
            for info in infos:
                addr = info[4][0]
                try:
                    resolved = ipaddress.ip_address(addr.split("%", 1)[0])
                except ValueError:
                    continue
                if _is_disallowed_ip(resolved):
                    raise ValueError("BYOK base_url resolves to a private, loopback, or CGNAT IP address")
    return cleaned.rstrip("/")


class ByokConfig:
    """Request-scoped bring-your-own-key settings. The plaintext secret is not a dataclass field,
    so dataclasses.asdict, repr, str and accidental dictionary snapshots cannot expose it."""

    __slots__ = ("provider", "model", "base_url", "_api_key", "_extra_headers", "allow_private_base_url")

    def __init__(
        self,
        provider: str,
        api_key: str,
        model: str | None = None,
        base_url: str | None = None,
        extra_headers: dict[str, str] | None = None,
        *,
        allow_private_base_url: bool = False,
    ):
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("BYOK api_key must be a non-empty string")
        cleaned_key = api_key.strip()
        if any(ch in cleaned_key for ch in ("\r", "\n", "\x00")):
            raise ValueError("BYOK api_key must not contain control or newline characters")
        self.provider = provider
        self._api_key = cleaned_key
        self.model = model
        self.allow_private_base_url = allow_private_base_url
        self.base_url = _validate_byok_base_url(base_url, allow_private=allow_private_base_url) if base_url else None
        self._extra_headers = dict(extra_headers or {})

    @property
    def api_key(self) -> str:
        return self._api_key

    @property
    def extra_headers(self) -> dict[str, str]:
        return dict(self._extra_headers)

    def __repr__(self) -> str:
        return (
            f"ByokConfig(provider={self.provider!r}, api_key='***redacted***', "
            f"model={self.model!r}, base_url={self.base_url!r}, extra_headers=***redacted***)"
        )

    __str__ = __repr__

    def safe_dict(self) -> dict[str, Any]:
        return {"provider": self.provider, "model": self.model, "base_url": self.base_url, "api_key": "***redacted***"}


@dataclass(frozen=True)
class ModelRequest:
    provider: str
    tier: Tier
    model: str
    messages: list[dict[str, Any]]
    system_prefix: str
    max_output_tokens: int
    input_tokens: int
    cache_control: dict[str, str] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    # Only providers with ``structured = True`` take these three.
    tools: list[dict[str, Any]] | None = None
    output_schema: dict[str, Any] | None = None
    effort: str | None = None
    timeout_s: float = 60.0


@dataclass
class ModelResponse:
    provider: str
    model: str
    text: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    raw: Any = field(default=None, repr=False)
    stop_reason: str | None = None
    content: list[dict[str, Any]] = field(default_factory=list, repr=False)  # as sent back in the next request


class ModelProvider(Protocol):
    name: str

    def configured(self) -> bool: ...

    async def complete(self, request: ModelRequest) -> ModelResponse: ...


async def _post(provider: str, client: httpx.AsyncClient | None, url: str, payload: dict[str, Any], headers: dict[str, str],
                timeout_s: float, secrets: list[str | None]) -> httpx.Response:
    """Send one request. ``ProviderUnavailable`` means it never arrived; ``AnswerLost`` that it may have, and may be charged."""
    close_client = client is None
    client = client or httpx.AsyncClient()
    try:
        return await client.post(url, json=payload, headers=headers, timeout=timeout_s)
    except httpx.TransportError as exc:
        if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
            raise ProviderUnavailable(provider, _redact(str(exc), secrets), retryable=True, secrets=secrets) from None
        raise AnswerLost(provider, type(exc).__name__, retryable=True) from None
    except Exception as exc:
        raise ProviderUnavailable(provider, _redact(str(exc), secrets), retryable=True, secrets=secrets) from None
    finally:
        if close_client:
            await client.aclose()


class AnthropicMessagesProvider:
    name = "claude_platform"
    vendor = "anthropic"
    structured = True

    def __init__(self, api_key: str | None = None, *, base_url: str = "https://api.anthropic.com", client: httpx.AsyncClient | None = None):
        self.api_key = api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY")
        self.base_url = base_url.rstrip("/")
        self.client = client

    def configured(self) -> bool:
        return bool(self.api_key)

    def build_payload(self, request: ModelRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_output_tokens,
            "messages": request.messages,
        }
        if request.system_prefix:
            payload["system"] = [{"type": "text", "text": request.system_prefix, "cache_control": request.cache_control or {"type": "ephemeral"}}]
        if request.tools:
            payload["tools"] = request.tools
        output = {}
        if request.effort:
            output["effort"] = request.effort
        if request.output_schema:
            output["format"] = {"type": "json_schema", "schema": request.output_schema}
        if output:
            payload["output_config"] = output
        return payload

    async def complete(self, request: ModelRequest) -> ModelResponse:
        if not self.configured():
            raise ProviderUnavailable(self.name, "API key is not configured", retryable=True)
        payload = self.build_payload(request)
        headers = {"x-api-key": self.api_key or "", "anthropic-version": "2026-10-21", "content-type": "application/json"}
        response = await _post(self.name, self.client, f"{self.base_url}/v1/messages", payload, headers, request.timeout_s, [self.api_key])
        if response.status_code >= 400:
            body_preview = response.text[:500]
            retryable = (
                response.status_code == 429
                or response.status_code >= 500
                or _is_anthropic_billing_exhausted(response.status_code, body_preview)
            )
            raise ProviderError(self.name, body_preview, status_code=response.status_code, retryable=retryable, secrets=[self.api_key]) from None
        try:
            data = response.json()
            content = data.get("content") or []
            text = "".join(block.get("text", "") for block in content if block.get("type") == "text")
            usage = data.get("usage", {})
            return ModelResponse(
                provider=self.name,
                model=request.model,
                text=text,
                input_tokens=int(usage.get("input_tokens", request.input_tokens)),
                output_tokens=int(usage.get("output_tokens", 0)),
                cost_usd=0.0,
                cache_creation_input_tokens=int(usage.get("cache_creation_input_tokens", 0) or 0),
                cache_read_input_tokens=int(usage.get("cache_read_input_tokens", 0) or 0),
                raw=data,
                stop_reason=data.get("stop_reason"),
                content=content,
            )
        except (ValueError, TypeError, AttributeError):
            raise AnswerLost(self.name, "the answer cannot be read", retryable=True) from None


_THINKING = {"low": "LOW", "medium": "MEDIUM", "high": "HIGH"}
_GEMINI_STOPS = {"STOP": "end_turn", "MAX_TOKENS": "max_tokens"}  # every other reason is Gemini declining to answer


class VertexAIProvider:
    """Gemini on Google Cloud. Messages, tools and answers have the shape the Claude provider uses; only this class knows
    how Gemini writes them. ``signature`` in a block is Gemini's, and has to come back with it in the next request."""

    name = "gcp_vertex"
    vendor = "vertex"
    structured = True

    def __init__(
        self,
        api_key: str | None = None,
        *,
        access_token: str | None = None,
        project: str | None = None,
        location: str = "global",
        client: httpx.AsyncClient | None = None,
    ):
        self.api_key = api_key if api_key is not None else os.environ.get("GOOGLE_API_KEY")
        self.access_token = access_token if access_token is not None else os.environ.get("GOOGLE_ACCESS_TOKEN")
        self.project = project or os.environ.get("TRIPWRIGHT_GCP_PROJECT", "tripwright-cloud")
        self.location = location
        self.client = client

    def configured(self) -> bool:
        return bool(self.api_key or self.access_token)

    def _url(self, model: str) -> str:
        host = "aiplatform.googleapis.com" if self.location == "global" else f"{self.location}-aiplatform.googleapis.com"
        return f"https://{host}/v1/projects/{self.project}/locations/{self.location}/publishers/google/models/{model}:generateContent"

    def build_payload(self, request: ModelRequest) -> dict[str, Any]:
        config: dict[str, Any] = {"maxOutputTokens": request.max_output_tokens}
        if request.effort:
            config["thinkingConfig"] = {"thinkingLevel": _THINKING[request.effort]}
        if request.output_schema:
            config |= {"responseMimeType": "application/json", "responseJsonSchema": request.output_schema}
        called: dict[str, str] = {}
        payload: dict[str, Any] = {"contents": [_to_gemini(message, called) for message in request.messages], "generationConfig": config}
        if request.system_prefix:
            payload["systemInstruction"] = {"parts": [{"text": request.system_prefix}]}
        if request.tools:
            payload["tools"] = [{"functionDeclarations": [
                {"name": tool["name"], "description": tool["description"], "parametersJsonSchema": tool["input_schema"]} for tool in request.tools]}]
        return payload

    async def complete(self, request: ModelRequest) -> ModelResponse:
        if not self.configured():
            raise ProviderUnavailable(self.name, "GCP Vertex credentials are not configured", retryable=True)
        if request.cache_control is not None:
            raise ProviderError(self.name, "Anthropic cache_control must never be sent to Vertex", retryable=False)
        secrets_ = [self.api_key, self.access_token]
        headers = {"x-goog-api-key": self.api_key} if self.api_key else {"authorization": f"Bearer {self.access_token}"}
        response = await _post(self.name, self.client, self._url(request.model), self.build_payload(request),
                               {**headers, "content-type": "application/json"}, request.timeout_s, secrets_)
        if response.status_code >= 400:
            retryable = response.status_code == 429 or response.status_code >= 500
            raise ProviderError(self.name, response.text[:500], status_code=response.status_code, retryable=retryable, secrets=secrets_) from None
        try:
            data = response.json()
            first = (data.get("candidates") or [{}])[0]
            content = _from_gemini(first.get("content", {}).get("parts") or [])
            usage = data.get("usageMetadata", {})
            cached = int(usage.get("cachedContentTokenCount", 0) or 0)
            stop = _GEMINI_STOPS.get(first.get("finishReason", "STOP" if content else ""), "refusal")
            return ModelResponse(
                provider=self.name,
                model=request.model,
                text="".join(block["text"] for block in content if block["type"] == "text"),
                input_tokens=int(usage.get("promptTokenCount", request.input_tokens)) - cached,
                output_tokens=int(usage.get("candidatesTokenCount", 0) or 0) + int(usage.get("thoughtsTokenCount", 0) or 0),
                cost_usd=0.0,
                cache_read_input_tokens=cached,
                raw=data,
                stop_reason="tool_use" if any(block["type"] == "tool_use" for block in content) else stop,
                content=content,
            )
        except (ValueError, TypeError, AttributeError, KeyError):
            raise AnswerLost(self.name, "the answer cannot be read", retryable=True) from None


def _to_gemini(message: dict[str, Any], called: dict[str, str]) -> dict[str, Any]:
    """``called`` collects the name of each tool call: a result carries only the call's id, and Gemini wants the name."""
    content = message.get("content", "")
    parts = []
    for block in content if isinstance(content, list) else [{"type": "text", "text": str(content)}]:
        if block["type"] == "tool_use":
            called[block["id"]] = block["name"]
            part: dict[str, Any] = {"functionCall": {"name": block["name"], "args": block["input"]}}
        elif block["type"] == "tool_result":
            part = {"functionResponse": {"name": called[block["tool_use_id"]], "response": {"result": block["content"]}}}
        elif block["type"] == "image":
            part = {"inlineData": {"mimeType": block["source"]["media_type"], "data": block["source"]["data"]}}
        else:
            part = {"text": block["text"]}
        if block.get("signature"):
            part["thoughtSignature"] = block["signature"]
        parts.append(part)
    return {"role": "model" if message.get("role") == "assistant" else "user", "parts": parts}


def _from_gemini(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    blocks = []
    for part in parts:
        if part.get("thought"):
            continue
        if "functionCall" in part:
            call = part["functionCall"]
            block = {"type": "tool_use", "id": call.get("id") or secrets.token_hex(6), "name": call["name"], "input": call.get("args") or {}}
        else:
            block = {"type": "text", "text": part.get("text", "")}
        if part.get("thoughtSignature"):
            block["signature"] = part["thoughtSignature"]
        blocks.append(block)
    return blocks


class OpenAICompatibleProvider:
    vendor = "openai-compatible"

    def __init__(self, name: str, base_url: str, api_key: str | None = None, *, default_model: str = "openai-compatible", client: httpx.AsyncClient | None = None, headers: dict[str, str] | None = None):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.default_model = default_model
        self.client = client
        self.headers = headers or {}

    def configured(self) -> bool:
        return bool(self.base_url)

    def build_payload(self, request: ModelRequest) -> dict[str, Any]:
        messages = ([{"role": "system", "content": request.system_prefix}] if request.system_prefix else []) + request.messages
        return {"model": request.model, "messages": messages, "max_tokens": request.max_output_tokens}

    async def complete(self, request: ModelRequest) -> ModelResponse:
        payload = self.build_payload(request)
        headers = dict(self.headers)
        if self.api_key:
            headers["authorization"] = f"Bearer {self.api_key}"
        close_client = self.client is None
        client = self.client or httpx.AsyncClient(timeout=60)
        header_secrets: list[str | None] = [self.api_key] + [
            v for k, v in self.headers.items()
            if isinstance(v, str) and len(v.strip()) >= 4 and k.lower() not in {"content-type", "accept", "user-agent"}
        ]
        try:
            response = await client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
        except Exception as exc:
            raise ProviderUnavailable(self.name, _redact(str(exc), header_secrets), retryable=True, secrets=header_secrets) from None
        finally:
            if close_client:
                await client.aclose()
        if response.status_code >= 400:
            retryable = response.status_code == 429 or response.status_code >= 500
            raise ProviderError(self.name, response.text[:500], status_code=response.status_code, retryable=retryable, secrets=header_secrets) from None
        data = response.json()
        choice = (data.get("choices") or [{}])[0]
        usage = data.get("usage", {})
        return ModelResponse(
            provider=self.name,
            model=request.model,
            text=str(choice.get("message", {}).get("content", "")),
            input_tokens=int(usage.get("prompt_tokens", request.input_tokens)),
            output_tokens=int(usage.get("completion_tokens", 0)),
            cost_usd=0.0,
            raw=data,
        )


class SpendBackend(Protocol):
    def get(self, key: str) -> float: ...
    def increment(self, key: str, amount: float) -> float: ...
    def expire(self) -> None: ...
    def erase(self, prefix: str) -> None: ...


class MemorySpendBackend:
    def __init__(self):
        self.values: dict[str, float] = {}
        self._receipts: dict[str, dict[str, Any]] = {}

    def get(self, key: str) -> float: return self.values.get(key, 0.0)
    def increment(self, key: str, amount: float) -> float:
        self.values[key] = self.values.get(key, 0.0) + amount
        return self.values[key]
    def expire(self) -> None:
        self._receipts = {key: row for key, row in self._receipts.items() if row["at"] >= time.time() - 2 * 86400}
    def erase(self, prefix: str) -> None:
        self.values = {key: amount for key, amount in self.values.items() if not key.startswith(prefix)}
    @contextmanager
    def transaction(self) -> Iterator[None]: yield
    def add_receipt(self, row: dict[str, Any]) -> None: self._receipts[row["id"]] = dict(row)
    def get_receipt(self, key: str) -> dict[str, Any] | None: return dict(self._receipts[key]) if key in self._receipts else None
    def update_receipt(self, key: str, **values: Any) -> None: self._receipts.get(key, {}).update(values)
    def delete_receipt(self, key: str) -> None: self._receipts.pop(key, None)
    def receipts(self, *, run: str | None = None, day: str | None = None) -> list[dict[str, Any]]:
        return [dict(row) for row in self._receipts.values()
                if (run is None or row["run"] == run) and (day is None or row["day"] == day)]

class SqliteSpendBackend:
    """Totals and receipts in a file, so a restart does not hand out the day's money again. Totals older than yesterday
    go; receipts stay two days."""

    def __init__(self, path: str | Path):
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        for sql in ("PRAGMA busy_timeout=2000", "PRAGMA journal_mode=WAL", "PRAGMA secure_delete=ON"):
            self._conn.execute(sql)
        self._conn.execute("CREATE TABLE IF NOT EXISTS totals (key TEXT PRIMARY KEY, amount REAL NOT NULL, "
                           "day TEXT NOT NULL DEFAULT CURRENT_DATE) WITHOUT ROWID")
        self._conn.execute("CREATE TABLE IF NOT EXISTS receipts (id TEXT PRIMARY KEY, run TEXT NOT NULL DEFAULT '', "
                           "day TEXT NOT NULL, at REAL NOT NULL, keys TEXT NOT NULL, amount REAL NOT NULL, status TEXT NOT NULL)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS receipts_run ON receipts(run)")

    def get(self, key: str) -> float:
        with self._lock:
            row = self._conn.execute("SELECT amount FROM totals WHERE key = ?", (key,)).fetchone()
        return row[0] if row else 0.0

    def increment(self, key: str, amount: float) -> float:
        with self._lock:
            return self._conn.execute(
                "INSERT INTO totals (key, amount) VALUES (?, ?) ON CONFLICT DO UPDATE SET amount = amount + excluded.amount "
                "RETURNING amount", (key, amount)).fetchone()[0]

    def expire(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM totals WHERE day < date('now', '-1 day')")
            self._conn.execute("DELETE FROM receipts WHERE at < ?", (time.time() - 2 * 86400,))

    def erase(self, prefix: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM totals WHERE substr(key, 1, ?) = ?", (len(prefix), prefix))
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    _COLS = "id, run, day, at, keys, amount, status"

    @staticmethod
    def _receipt(row: tuple[Any, ...]) -> dict[str, Any]:
        return {"id": row[0], "run": row[1], "day": row[2], "at": row[3], "keys": json.loads(row[4]), "amount": row[5], "status": row[6]}

    def add_receipt(self, row: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute("INSERT INTO receipts (id, run, day, at, keys, amount, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
                               (row["id"], row["run"], row["day"], row["at"], json.dumps(row["keys"]), row["amount"], row["status"]))

    def get_receipt(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(f"SELECT {self._COLS} FROM receipts WHERE id = ?", (key,)).fetchone()
        return self._receipt(row) if row else None

    def update_receipt(self, key: str, **values: Any) -> None:
        if "keys" in values:
            values["keys"] = json.dumps(values["keys"])
        with self._lock:
            if values:
                self._conn.execute(f"UPDATE receipts SET {', '.join(f'{name} = ?' for name in values)} WHERE id = ?",
                                   (*values.values(), key))

    def delete_receipt(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM receipts WHERE id = ?", (key,))

    def receipts(self, *, run: str | None = None, day: str | None = None) -> list[dict[str, Any]]:
        where, values = [], []
        if run is not None:
            where.append("run = ?"); values.append(run)
        if day is not None:
            where.append("day = ?"); values.append(day)
        with self._lock:
            return [self._receipt(row) for row in self._conn.execute(
                f"SELECT {self._COLS} FROM receipts" + (f" WHERE {' AND '.join(where)}" if where else ""), values).fetchall()]

    def close(self) -> None:
        self._conn.close()


class RedisSpendBackend(MemorySpendBackend):
    """Redis/Valkey totals plus receipts held beside them in this process; the hosted site uses SqliteSpendBackend."""

    def __init__(self, client: Any, *, prefix: str = "tripwright:spend:"):
        super().__init__()
        self.client, self.prefix = client, prefix

    def _key(self, key: str) -> str: return self.prefix + key
    def get(self, key: str) -> float:
        value = self.client.get(self._key(key))
        return float(value.decode() if isinstance(value, bytes) else value) if value is not None else 0.0
    def increment(self, key: str, amount: float) -> float:
        value = self.client.incrbyfloat(self._key(key), amount)
        return float(value.decode() if isinstance(value, bytes) else value)
    def erase(self, prefix: str) -> None:
        for key in list(self.client.scan_iter(match=self._key(prefix) + "*")):
            self.client.delete(key)

class SpendLedger:
    """Run, account and site limits, request rate, and receipts for what was reserved and settled."""

    def __init__(self, backend: SpendBackend | None = None, *, site_daily_limit_usd: float = DEFAULT_SITE_DAILY_LIMIT_USD,
                 account_daily_limit_usd: float | None = None, user_daily_limit_usd: float | None = None,
                 user_rate_per_minute: int = 30, user_daily_asks: int | None = None, auth: Any | None = None,
                 unlimited: Iterable[str] = frozenset()):
        self.user_daily_asks, self.backend = user_daily_asks, backend or MemorySpendBackend()
        self.site_daily_limit_usd, self.account_daily_limit_usd, self.user_daily_limit_usd = site_daily_limit_usd, account_daily_limit_usd, user_daily_limit_usd
        self.user_rate_per_minute, self._auth, self._unlimited = user_rate_per_minute, auth, frozenset(unlimited)
        self._erased: set[str] = set()
        self._lock = threading.RLock()

    def erase(self, user_id: str) -> None:
        """Forget what the account id used; a reserved question keeps its other keys, so the site's total still holds the
        money without saying whose it was. Counts under sign-in digests stay for the daily limit."""
        with self._lock:
            self._erased.add(user_id)
            prefix = f"user:{user_id}:"
            self.backend.erase(prefix)
            for row in self.backend.receipts():
                if any(key.startswith(prefix) for key in row["keys"]):
                    keys = [key for key in row["keys"] if not key.startswith(prefix)]
                    self.backend.update_receipt(row["id"], keys=keys) if keys else self.backend.delete_receipt(row["id"])
            self.backend.erase(prefix)  # flush what the rewritten receipts left in the journal

    def expire(self) -> None: self.backend.expire()
    def _add(self, user_id: str, key: str, amount: float) -> float:
        return 0.0 if user_id in self._erased else self.backend.increment(key, amount)

    def _identities(self, user_id: str) -> list[Any]:
        return list(self._auth.list_identities(user_id)) if self._auth is not None else []

    def _account_keys(self, user_id: str, now: datetime | None = None) -> list[str]:
        identities = self._identities(user_id)
        if not identities:
            names = [user_id]
        else:
            from tripwright.platform.allowance import sign_in_digest
            key = self._auth.derive_key("allowance/v1")
            names = [sign_in_digest(key, one.provider, one.external_id) for one in identities]
        return [f"account:{name}:cost:{(now or datetime.now(timezone.utc)).strftime('%Y-%m-%d')}" for name in names]

    def _is_unlimited(self, user_id: str) -> bool:
        return user_id in self._unlimited or any(f"{one.provider}:{one.external_id}" in self._unlimited for one in self._identities(user_id))

    def keys(self, user_id: str, now: datetime | None = None) -> tuple[str, str, str]:
        moment = now or datetime.now(timezone.utc)
        return f"user:{user_id}:cost:{moment:%Y-%m-%d}", f"site:cost:{moment:%Y-%m-%d}", f"user:{user_id}:rate:{moment:%Y-%m-%dT%H:%M}"

    def _account_total(self, user_id: str, account_keys: list[str], user_key: str, day: str) -> float:
        """Today's spend counted once per receipt, both sides of a joined account included; old totals keys with no
        receipt still count."""
        wanted = set(account_keys) | {user_key}
        total, new_on = 0.0, {key: 0.0 for key in wanted}
        for row in self.backend.receipts(day=day):
            recorded = wanted & set(row["keys"])
            if recorded:
                total += row["amount"]
                for key in recorded:
                    new_on[key] += row["amount"]
        legacy = max((self.backend.get(key) - new_on[key] for key in wanted), default=0.0)
        return total + max(0.0, legacy)

    def _run_total(self, run: str) -> float:
        return sum(row["amount"] for row in self.backend.receipts(run=run))

    def run_total(self, run: str) -> float:
        with self._lock: return self._run_total(run)

    def run_questions(self, run: str) -> int:
        with self._lock: return len(self.backend.receipts(run=run))

    def left_limits(self, user_id: str, *, now: datetime | None = None, run: str | None = None,
                    run_limit_usd: float | None = None) -> dict[str, float]:
        moment = now or datetime.now(timezone.utc)
        day = moment.strftime("%Y-%m-%d")
        user_key, site_key, _ = self.keys(user_id, moment)
        account_keys = self._account_keys(user_id, moment) if self.account_daily_limit_usd is not None else []
        with self._lock:
            left = {"site_daily_cost": self.site_daily_limit_usd - self.backend.get(site_key)}
            if self.account_daily_limit_usd is not None and not self._is_unlimited(user_id):
                left["account_daily_cost"] = self.account_daily_limit_usd - self._account_total(user_id, account_keys, user_key, day)
            if self.user_daily_limit_usd is not None:
                left["user_daily_cost"] = self.user_daily_limit_usd - self.backend.get(user_key)
            if run is not None and run_limit_usd is not None:
                left["run_cost"] = run_limit_usd - self._run_total(run)
            return left

    def remaining(self, user_id: str, *, now: datetime | None = None, run: str | None = None, run_limit_usd: float | None = None) -> float:
        return min(self.left_limits(user_id, now=now, run=run, run_limit_usd=run_limit_usd).values())

    def check_and_reserve(self, user_id: str, estimated_cost_usd: float, *, now: datetime | None = None, own_pace: bool = False,
                          run: str | None = None, run_limit_usd: float | None = None) -> str:
        """One transaction: check the run, account and site caps, reserve the highest price, and write a receipt."""
        moment = now or datetime.now(timezone.utc)
        day = moment.strftime("%Y-%m-%d")
        user_key, site_key, rate_key = self.keys(user_id, moment)
        account_keys = self._account_keys(user_id, moment) if self.account_daily_limit_usd is not None else []
        with self._lock:
            with self.backend.transaction():
                rate = 0 if own_pace else self._add(user_id, rate_key, 1)
                if rate > self.user_rate_per_minute:
                    raise BudgetExceededError(kind="user_rate", user_id=user_id, limit=self.user_rate_per_minute, current=rate, unit="requests/minute")
                site_total = self.backend.get(site_key)
                if site_total + estimated_cost_usd > self.site_daily_limit_usd:
                    raise BudgetExceededError(kind="site_daily_cost", user_id=user_id, limit=self.site_daily_limit_usd, current=site_total, unit="USD/day")
                if self.account_daily_limit_usd is not None and not self._is_unlimited(user_id):
                    account_total = self._account_total(user_id, account_keys, user_key, day)
                    if account_total + estimated_cost_usd > self.account_daily_limit_usd:
                        raise BudgetExceededError(kind="account_daily_cost", user_id=user_id, limit=self.account_daily_limit_usd, current=account_total, unit="USD/day")
                user_total = self.backend.get(user_key)
                if self.user_daily_limit_usd is not None and user_total + estimated_cost_usd > self.user_daily_limit_usd:
                    raise BudgetExceededError(kind="user_daily_cost", user_id=user_id, limit=self.user_daily_limit_usd, current=user_total, unit="USD/day")
                if run is not None and run_limit_usd is not None:
                    run_total = self._run_total(run)
                    if run_total + estimated_cost_usd > run_limit_usd:
                        raise BudgetExceededError(kind="run_cost", user_id=user_id, limit=run_limit_usd, current=run_total, unit="USD/run")
                for key in (user_key, *account_keys):
                    self._add(user_id, key, estimated_cost_usd)
                self.backend.increment(site_key, estimated_cost_usd)
                receipt_id = secrets.token_hex(8)
                self.backend.add_receipt({"id": receipt_id, "run": run or "", "day": day, "at": moment.timestamp(),
                                          "keys": [user_key, *account_keys, site_key], "amount": estimated_cost_usd, "status": "reserved"})
                return receipt_id

    @contextmanager
    def one_ask(self, user_id: str, *, now: datetime | None = None) -> Iterator[None]:
        """Count one thing a person asked for, however many requests it takes."""
        now = now or datetime.now(timezone.utc)
        spent = self.keys(user_id, now)[0]
        before = self.backend.get(spent)
        self._take_ask(user_id, now)
        try:
            yield
        except BaseException:
            if self.user_daily_asks is not None and self.backend.get(spent) - before < 1e-9:
                self._add(user_id, self._asks_key(user_id, now), -1)
            raise

    def _take_ask(self, user_id: str, now: datetime) -> None:
        if self.user_daily_asks is None:
            return
        key = self._asks_key(user_id, now)
        used = self._add(user_id, key, 1)
        if used > self.user_daily_asks:
            self._add(user_id, key, -1)
            raise BudgetExceededError(kind="user_daily_asks", user_id=user_id, limit=self.user_daily_asks, current=used - 1, unit="asks/day")

    def _asks_key(self, user_id: str, now: datetime | None) -> str:
        return f"user:{user_id}:asks:{(now or datetime.now(timezone.utc)):%Y-%m-%d}"

    def _settle_receipt(self, receipt_id: str, actual_cost_usd: float) -> None:
        with self.backend.transaction():
            row = self.backend.get_receipt(receipt_id)
            if row is None or row["status"] != "reserved":
                return
            delta = actual_cost_usd - row["amount"]
            if delta:
                for key in row["keys"]:
                    self.backend.increment(key, delta)
            self.backend.update_receipt(receipt_id, amount=actual_cost_usd, status="settled")

    def settle(self, receipt_or_user: str, second: float, third: float | None = None, *, now: datetime | None = None) -> None:
        """Settle one receipt by id, or by the older (user, reserved, actual) form."""
        with self._lock:
            if third is None:
                self._settle_receipt(receipt_or_user, second)
                return
            user_id, reserved, actual = receipt_or_user, second, third
            match = next((row for row in reversed(self.backend.receipts())
                          if row["status"] == "reserved" and abs(row["amount"] - reserved) < 1e-9
                          and any(key.startswith(f"user:{user_id}:") for key in row["keys"])), None)
            if match is not None:
                self._settle_receipt(match["id"], actual)
                return
            delta = actual - reserved
            if delta:
                user_key, site_key, _ = self.keys(user_id, now)
                self._add(user_id, user_key, delta)
                if self.account_daily_limit_usd is not None:
                    for key in self._account_keys(user_id, now):
                        self._add(user_id, key, delta)
                self.backend.increment(site_key, delta)

    def refund(self, receipt_or_user: str, reserved: float | None = None, *, now: datetime | None = None) -> None:
        with self._lock:
            if reserved is not None:
                self.settle(receipt_or_user, reserved, 0.0, now=now)
                return
            with self.backend.transaction():
                row = self.backend.get_receipt(receipt_or_user)
                if row is None or row["status"] != "reserved":
                    return
                for key in row["keys"]:
                    self.backend.increment(key, -row["amount"])
                self.backend.delete_receipt(receipt_or_user)

IMAGE_TOKENS = 2_000  # more than either vendor counts for one screenshot


def estimate_input_tokens(messages: list[dict[str, Any]], system_prefix: str = "") -> int:
    """Conservative pre-call estimate: ASCII text is about four characters per token, while CJK
    and other non-ASCII text is counted close to one token per character so the Haiku cliff is not crossed."""

    def units(value: Any) -> float:
        if isinstance(value, str):
            return sum(0.25 if ord(char) < 128 else 1.0 for char in value)
        if isinstance(value, dict):
            return IMAGE_TOKENS if value.get("type") == "image" else sum(units(item) for item in value.values())
        if isinstance(value, (list, tuple)):
            return sum(units(item) for item in value)
        return units(str(value)) if value is not None else 0

    return max(1, math.ceil(units(system_prefix) + units(messages)))


def input_token_bound(messages: list[dict[str, Any]], system_prefix: str = "", tools: list[dict[str, Any]] | None = None,
                      output_schema: dict[str, Any] | None = None) -> int:
    """A close upper bound on the input tokens of one request: one token cannot stand for more than one character of the
    serialized text (non-ASCII text is not counted as three bytes here; images count as ``IMAGE_TOKENS``). Used to reserve
    the highest possible cost before sending without blocking a normal Chinese trip on three times its size."""
    def chars_of(value: Any) -> int:
        if isinstance(value, str):
            return len(json.dumps(value, ensure_ascii=False))
        if isinstance(value, dict):
            if value.get("type") == "image":
                return IMAGE_TOKENS
            return 2 + sum(chars_of(str(key)) + chars_of(item) + 1 for key, item in value.items())
        if isinstance(value, (list, tuple)):
            return 2 + sum(chars_of(item) + 1 for item in value)
        return len(str(value)) if value is not None else 0

    return max(1, chars_of(system_prefix) + chars_of(messages) + chars_of(tools) + chars_of(output_schema))


def cost_for(
    model: str,
    input_tokens: int,
    output_tokens: int,
    pricing: dict[str, tuple[float, float]],
    *,
    cache_creation_input_tokens: int = 0,
    cache_read_input_tokens: int = 0,
) -> float:
    input_price, output_price = pricing.get(model, pricing.get("openai-compatible", (0.5, 2.0)))
    effective_input = (
        input_tokens
        + cache_creation_input_tokens * 1.25
        + cache_read_input_tokens * CACHE_READ_SHARE.get(model, 0.10)
    )
    return (effective_input * input_price + output_tokens * output_price) / 1_000_000


class ModelRouter:
    """Tiered dual-vendor router with hard input, spend and cache-isolation guardrails."""

    def __init__(
        self,
        providers: dict[str, ModelProvider] | None = None,
        *,
        ledger: SpendLedger | None = None,
        provider_order: list[str] | None = None,
        official_cloud: bool = True,
        haiku_overflow: Literal["upgrade", "fallback", "error"] = "upgrade",
        pricing: dict[str, tuple[float, float]] | None = None,
        byok_provider_factory: Any | None = None,
        circuit_breaker_threshold: int = 3,
        circuit_breaker_seconds: float = 60.0,
        claude_reasoning_model: str = CLAUDE_SONNET_MODEL,
    ):
        self.claude_reasoning_model = claude_reasoning_model
        self.providers: dict[str, ModelProvider] = providers if providers is not None else {
            "claude_platform": AnthropicMessagesProvider(),
            "gcp_vertex": VertexAIProvider(),
        }
        self.ledger = ledger or SpendLedger()
        self.official_cloud = official_cloud
        self.haiku_overflow = haiku_overflow
        self.pricing = dict(DEFAULT_MODEL_PRICING | (pricing or {}))
        if provider_order is not None:
            self.provider_order = list(provider_order)
        else:
            preferred = [name for name in ("claude_platform", "gcp_vertex") if name in self.providers]
            rest = [name for name in self.providers if name not in preferred]
            self.provider_order = preferred + rest
        self.byok_provider_factory = byok_provider_factory
        self.circuit_breaker_threshold = circuit_breaker_threshold
        self.circuit_breaker_seconds = circuit_breaker_seconds
        self._provider_failures: dict[str, int] = {}
        self._circuit_open_until: dict[str, float] = {}
        self.telemetry: list[dict[str, Any]] = []

    @property
    def vendor(self) -> str:
        """The vendor that is asked first, and so the one that reads what a traveler writes."""
        return self.providers[self._candidates("fast")[0]].vendor

    def price(self, tier: Tier, input_tokens: int, output_tokens: int) -> float:
        """What a request of this size costs in US dollars at the vendor that is asked first."""
        name = self._candidates(tier)[0]
        return cost_for(self._model_for(name, tier, input_tokens, self.providers[name]), input_tokens, output_tokens, self.pricing)

    def highest_cost(self, tier: Tier, messages: list[dict[str, Any]], *, system_prefix: str = "", tools: list[dict[str, Any]] | None = None,
                     output_schema: dict[str, Any] | None = None, max_output_tokens: int = 0) -> float:
        """The most a call of this size and this output limit can cost, at any provider it may ask."""
        tokens = input_token_bound(messages, system_prefix, tools, output_schema)
        return max((self._estimate_for(name, tier, tokens, max_output_tokens) for name in self._candidates(tier)), default=0.0)

    def register_provider(self, name: str, provider: ModelProvider, *, first: bool = False) -> None:
        self.providers[name] = provider
        if name in self.provider_order:
            self.provider_order.remove(name)
        self.provider_order.insert(0 if first else len(self.provider_order), name)

    def register_openai_compatible(self, name: str, base_url: str, *, api_key: str | None = None, default_model: str = "openai-compatible", first: bool = False) -> OpenAICompatibleProvider:
        provider = OpenAICompatibleProvider(name, base_url, api_key, default_model=default_model)
        self.register_provider(name, provider, first=first)
        return provider

    async def complete(
        self,
        tier: Tier,
        messages: list[dict[str, Any]],
        *,
        system_prefix: str,
        byok: ByokConfig | None = None,
        max_output_tokens: int = 2048,
        user_id: str = "anonymous",
        input_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        output_schema: dict[str, Any] | None = None,
        effort: str | None = None,
        timeout_s: float = 60.0,
        own_pace: bool = False,
        run: str | None = None,
        run_limit_usd: float | None = None,
    ) -> ModelResponse:
        shape = {"tools": tools, "output_schema": output_schema, "effort": effort, "timeout_s": timeout_s}
        if tier not in ("fast", "reasoning", "multimodal"):
            raise ValueError("tier must be fast, reasoning or multimodal")
        estimated = estimate_input_tokens([messages, tools, output_schema], system_prefix)
        bound = input_token_bound(messages, system_prefix, tools, output_schema)
        if input_tokens is not None:
            if int(input_tokens) < 0:
                raise ValueError("input_tokens must be >= 0")
            tokens = max(int(input_tokens), estimated, bound)
        else:
            tokens = max(estimated, bound)
        if max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be > 0")
        if byok is not None:
            provider = self.byok_provider_factory(byok) if self.byok_provider_factory is not None else self._byok_provider(byok)
            model = byok.model or self._model_for(provider.name, tier, tokens, provider)
            request = self._request(provider.name, tier, model, messages, system_prefix, max_output_tokens, tokens, **shape)
            response = await self._call(provider, request)
            response.cost_usd = 0.0
            self._telemetry("byok", request, response, note="byok_zero_persistence")
            return response

        candidates = [name for name in self._candidates(tier)
                      if not (tools or output_schema) or getattr(self.providers[name], "structured", False)]
        if not candidates:
            raise ProviderUnavailable("model_router", "no model providers are registered", retryable=True)
        estimates = [self._estimate_for(name, tier, tokens, max_output_tokens) for name in candidates]
        asked_at = datetime.now(timezone.utc)  # an answer after midnight settles the day it was reserved on
        receipt = self.ledger.check_and_reserve(user_id, max(estimates, default=0.0), now=asked_at, own_pace=own_pace,
                                                run=run, run_limit_usd=run_limit_usd)
        errors: list[str] = []
        kept = in_flight = False  # a 500 or an answer lost may cost money; 429/503 or never reached does not
        try:
            for index, name in enumerate(candidates):
                provider = self.providers[name]
                if self._circuit_open(name):
                    errors.append(f"{name}: health circuit is open")
                    self._telemetry("fallback", None, None, provider=name, reason="health_circuit_open")
                    continue
                if not provider.configured():
                    errors.append(f"{name}: not configured")
                    self._telemetry("fallback", None, None, provider=name, reason="not_configured")
                    continue
                try:
                    model = self._model_for(name, tier, tokens, provider)
                except HaikuInputLimitError:
                    raise
                except ProviderError as exc:
                    errors.append(str(exc))
                    self._telemetry("fallback", None, None, provider=name, reason="haiku_guardrail_fallback")
                    continue
                request = self._request(name, tier, model, messages, system_prefix, max_output_tokens, tokens, **shape)
                try:
                    in_flight = True
                    response = await self._call(provider, request)
                except AnswerLost:
                    raise
                except ProviderError as exc:
                    in_flight = False
                    if exc.status_code not in (None, 429, 503, 529):
                        kept = True  # the vendor answered with an error: the question counts and may have cost
                    errors.append(str(exc))
                    retryable = exc.retryable or exc.status_code == 429 or (exc.status_code is not None and exc.status_code >= 500)
                    self._telemetry("fallback", request, None, provider=name, reason="retryable_error" if retryable else "provider_error", status_code=exc.status_code)
                    if retryable:
                        self._record_provider_failure(name)
                    if retryable and index + 1 < len(candidates):
                        continue
                    raise
                self._provider_failures.pop(name, None)
                actual = cost_for(
                    response.model,
                    response.input_tokens,
                    response.output_tokens,
                    self.pricing,
                    cache_creation_input_tokens=response.cache_creation_input_tokens,
                    cache_read_input_tokens=response.cache_read_input_tokens,
                )
                response.cost_usd = actual
                self.ledger.settle(receipt, actual, now=asked_at)
                self._telemetry("success", request, response)
                return response
        except BaseException:  # also when the caller stopped waiting
            if not (kept or in_flight):
                self.ledger.refund(receipt, now=asked_at)
            raise
        if not (kept or in_flight):
            self.ledger.refund(receipt, now=asked_at)
        raise ProviderUnavailable("model_router", "; ".join(errors) or "no configured provider", retryable=True)

    def _circuit_open(self, name: str) -> bool:
        return self._circuit_open_until.get(name, 0.0) > time.time()

    def _record_provider_failure(self, name: str) -> None:
        count = self._provider_failures.get(name, 0) + 1
        self._provider_failures[name] = count
        if count >= self.circuit_breaker_threshold:
            self._circuit_open_until[name] = time.time() + self.circuit_breaker_seconds
            self._provider_failures[name] = 0
            self._telemetry("circuit_open", None, None, provider=name, seconds=self.circuit_breaker_seconds)

    def _candidates(self, tier: Tier) -> list[str]:
        if not self.official_cloud:
            return list(self.provider_order)
        if tier == "multimodal":
            preferred = ["gcp_vertex", "claude_platform"]
        else:
            preferred = ["claude_platform", "gcp_vertex"]
        ordered = [name for name in preferred if name in self.provider_order]
        return ordered + [name for name in self.provider_order if name not in ordered]

    def _model_for(self, name: str, tier: Tier, input_tokens: int, provider: ModelProvider) -> str:
        vendor = getattr(provider, "vendor", name)
        if vendor == "anthropic" or name == "claude_platform":
            if tier == "fast":
                if input_tokens > HAIKU_MAX_INPUT_TOKENS:
                    if self.haiku_overflow == "error":
                        raise HaikuInputLimitError(input_tokens)
                    if self.haiku_overflow == "fallback":
                        raise ProviderError(name, "Haiku input guardrail sends this request to the fallback provider", retryable=True)
                    return CLAUDE_SONNET_MODEL
                return CLAUDE_HAIKU_MODEL
            return self.claude_reasoning_model
        if vendor == "vertex" or name == "gcp_vertex":
            if tier == "fast":
                return VERTEX_FAST_MODEL
            if tier == "reasoning":
                return VERTEX_REASONING_MODEL
            return VERTEX_MULTIMODAL_MODEL
        return getattr(provider, "default_model", "openai-compatible")

    def _request(self, name: str, tier: Tier, model: str, messages: list[dict[str, Any]], system_prefix: str, max_output_tokens: int, input_tokens: int, **shape: Any) -> ModelRequest:
        provider = self.providers.get(name)
        vendor = getattr(provider, "vendor", name) if provider is not None else name
        cache = {"type": "ephemeral"} if vendor == "anthropic" or name == "claude_platform" else None
        return ModelRequest(
            provider=name,
            tier=tier,
            model=model,
            messages=messages,
            system_prefix=system_prefix,
            max_output_tokens=max_output_tokens,
            input_tokens=input_tokens,
            cache_control=cache,
            **shape,
        )

    async def _call(self, provider: ModelProvider, request: ModelRequest) -> ModelResponse:
        secrets: list[str | None] = [getattr(provider, "api_key", None), getattr(provider, "access_token", None)]
        prov_headers = getattr(provider, "headers", None)
        if isinstance(prov_headers, dict):
            for k, v in prov_headers.items():
                if isinstance(v, str) and len(v.strip()) >= 4 and str(k).lower() not in {"content-type", "accept", "user-agent"}:
                    secrets.append(v)
        try:
            return await provider.complete(request)
        except AnswerLost:
            raise
        except ProviderError as exc:
            redacted = _redact(str(exc), secrets)
            raise ProviderError(
                exc.provider,
                redacted,
                status_code=exc.status_code,
                retryable=exc.retryable,
                secrets=secrets,
            ) from None
        except Exception as exc:
            retryable = isinstance(exc, (TimeoutError, ConnectionError, httpx.HTTPError))
            raise ProviderError(provider.name, _redact(str(exc), secrets), retryable=retryable, secrets=secrets) from None

    def _estimate_for(self, name: str, tier: Tier, tokens: int, max_output_tokens: int) -> float:
        provider = self.providers[name]
        try:
            model = self._model_for(name, tier, tokens, provider)
        except ProviderError:
            if name == "claude_platform" and "gcp_vertex" in self.providers:
                model = self._model_for("gcp_vertex", tier, tokens, self.providers["gcp_vertex"])
            else:
                model = getattr(provider, "default_model", "openai-compatible")
        except HaikuInputLimitError:
            model = CLAUDE_HAIKU_MODEL
        return cost_for(model, tokens, max_output_tokens, self.pricing)

    def _byok_provider(self, byok: ByokConfig) -> ModelProvider:
        if byok.provider in ("anthropic", "claude", "claude_platform"):
            return AnthropicMessagesProvider(byok.api_key, base_url=byok.base_url or "https://api.anthropic.com")
        if byok.provider in ("vertex", "gcp", "gcp_vertex"):
            return VertexAIProvider(api_key=byok.api_key, access_token="")
        if not byok.base_url:
            raise ValueError("OpenAI-compatible BYOK needs base_url")
        return OpenAICompatibleProvider("byok_openai_compatible", byok.base_url, byok.api_key, default_model=byok.model or "openai-compatible", headers=byok.extra_headers)

    def _telemetry(self, event: str, request: ModelRequest | None, response: ModelResponse | None, **extra: Any) -> None:
        row: dict[str, Any] = {"event": event, "ts": time.time(), **extra}
        if request is not None:
            row.update({"provider": request.provider, "tier": request.tier, "model": request.model, "input_tokens": request.input_tokens})
        if response is not None:
            row.update({"provider": response.provider, "model": response.model, "output_tokens": response.output_tokens, "cost_usd": response.cost_usd})
        self.telemetry.append(row)


async def complete_syncless(router: ModelRouter, *args: Any, **kwargs: Any) -> ModelResponse:
    """Small convenience wrapper for scripts that do not keep an event loop object."""
    return await router.complete(*args, **kwargs)


def run_sync(router: ModelRouter, *args: Any, **kwargs: Any) -> ModelResponse:
    return asyncio.run(router.complete(*args, **kwargs))
