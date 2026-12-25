from __future__ import annotations

import asyncio

import pytest

from tripwright.platform.model_router import (
    BYOK_GUIDANCE,
    AnswerLost,
    CLAUDE_HAIKU_MODEL,
    CLAUDE_SONNET_MODEL,
    DEFAULT_MODEL_PRICING,
    HAIKU_MAX_INPUT_TOKENS,
    VERTEX_FAST_MODEL,
    BudgetExceededError,
    ByokConfig,
    HaikuInputLimitError,
    MemorySpendBackend,
    ModelResponse,
    ModelRouter,
    ProviderError,
    ProviderUnavailable,
    RedisSpendBackend,
    SpendLedger,
    SqliteSpendBackend,
)


class FakeProvider:
    def __init__(self, name, vendor, *, configured=True, error=None, default_model="fake-custom"):
        self.name = name
        self.vendor = vendor
        self._configured = configured
        self.error = error
        self.default_model = default_model
        self.calls = []
        self.api_key = "fake-test-key-0000"

    def configured(self):
        return self._configured

    async def complete(self, request):
        self.calls.append(request)
        if self.error is not None:
            raise self.error
        return ModelResponse(
            provider=self.name,
            model=request.model,
            text="ok",
            input_tokens=request.input_tokens,
            output_tokens=11,
            cost_usd=0.0,
        )


def run(coro):
    return asyncio.run(coro)


def messages():
    return [{"role": "user", "content": "hello"}]


def router_with(claude, vertex, **kwargs):
    return ModelRouter(
        {"claude_platform": claude, "gcp_vertex": vertex},
        ledger=SpendLedger(MemorySpendBackend(), site_daily_limit_usd=2.0, user_rate_per_minute=100),
        **kwargs,
    )


def test_claude_platform_is_primary_and_uses_ephemeral_cache():
    claude = FakeProvider("claude_platform", "anthropic")
    vertex = FakeProvider("gcp_vertex", "vertex")
    router = router_with(claude, vertex)
    response = run(router.complete("fast", messages(), system_prefix="stable prefix", input_tokens=100))
    assert response.provider == "claude_platform"
    assert response.model == CLAUDE_HAIKU_MODEL
    assert claude.calls[0].cache_control == {"type": "ephemeral"}
    assert vertex.calls == []


def test_reasoning_tier_uses_sonnet_on_claude_platform():
    claude = FakeProvider("claude_platform", "anthropic")
    vertex = FakeProvider("gcp_vertex", "vertex")
    router = router_with(claude, vertex)
    response = run(router.complete("reasoning", messages(), system_prefix="stable prefix", input_tokens=100))
    assert response.model == CLAUDE_SONNET_MODEL


def test_haiku_85k_hard_guardrail_upgrades_instead_of_crossing_price_cliff():
    claude = FakeProvider("claude_platform", "anthropic")
    vertex = FakeProvider("gcp_vertex", "vertex")
    router = router_with(claude, vertex)
    response = run(router.complete("fast", messages(), system_prefix="stable prefix", input_tokens=HAIKU_MAX_INPUT_TOKENS + 1))
    assert response.provider == "claude_platform"
    assert response.model == CLAUDE_SONNET_MODEL
    assert claude.calls[0].model == CLAUDE_SONNET_MODEL


def test_haiku_85k_error_policy_intercepts_before_provider_call():
    claude = FakeProvider("claude_platform", "anthropic")
    vertex = FakeProvider("gcp_vertex", "vertex")
    router = router_with(claude, vertex, haiku_overflow="error")
    with pytest.raises(HaikuInputLimitError):
        run(router.complete("fast", messages(), system_prefix="stable prefix", input_tokens=HAIKU_MAX_INPUT_TOKENS + 1))
    assert claude.calls == []
    assert vertex.calls == []


def test_missing_claude_key_falls_back_to_vertex_flash_lite_without_cache_control():
    claude = FakeProvider("claude_platform", "anthropic", configured=False)
    vertex = FakeProvider("gcp_vertex", "vertex")
    router = router_with(claude, vertex)
    response = run(router.complete("fast", messages(), system_prefix="stable prefix", input_tokens=100))
    assert response.provider == "gcp_vertex"
    assert response.model == VERTEX_FAST_MODEL
    assert vertex.calls[0].cache_control is None


def test_claude_429_falls_back_to_vertex_and_cache_headers_stay_isolated():
    claude = FakeProvider(
        "claude_platform",
        "anthropic",
        error=ProviderError("claude_platform", "rate limited", status_code=429, retryable=True),
    )
    vertex = FakeProvider("gcp_vertex", "vertex")
    router = router_with(claude, vertex)
    response = run(router.complete("fast", messages(), system_prefix="stable prefix", input_tokens=100))
    assert response.provider == "gcp_vertex"
    assert claude.calls[0].cache_control == {"type": "ephemeral"}
    assert vertex.calls[0].cache_control is None
    assert any(row.get("event") == "fallback" and row.get("provider") == "claude_platform" for row in router.telemetry)


def test_site_daily_two_dollar_circuit_breaker_blocks_before_paid_call():
    claude = FakeProvider("claude_platform", "anthropic")
    vertex = FakeProvider("gcp_vertex", "vertex")
    router = router_with(claude, vertex, pricing={CLAUDE_HAIKU_MODEL: (10000.0, 0.0)})
    with pytest.raises(BudgetExceededError) as caught:
        run(router.complete("fast", messages(), system_prefix="stable prefix", input_tokens=1000))
    assert caught.value.kind == "site_daily_cost"
    assert BYOK_GUIDANCE in str(caught.value)
    assert claude.calls == []
    assert vertex.calls == []


def test_byok_repr_exception_and_telemetry_never_leak_plaintext_key(monkeypatch, caplog):
    key = "fake-test-key-0000"
    byok = ByokConfig(provider="openai_compatible", api_key=key, model="fake-byok-model", base_url="https://example.invalid")
    provider = FakeProvider("byok_openai_compatible", "openai-compatible", default_model="fake-byok-model")
    provider.api_key = key
    router = router_with(FakeProvider("claude_platform", "anthropic"), FakeProvider("gcp_vertex", "vertex"))
    monkeypatch.setattr(router, "_byok_provider", lambda config: provider)

    response = run(router.complete("fast", messages(), system_prefix="stable prefix", byok=byok, input_tokens=100))
    assert response.provider == "byok_openai_compatible"
    assert provider.calls[0].cache_control is None

    provider.error = ProviderError("byok_openai_compatible", f"upstream echoed {key}")
    with pytest.raises(ProviderError) as caught:
        run(router.complete("fast", messages(), system_prefix="stable prefix", byok=byok, input_tokens=100))
    serialized = repr(byok) + str(byok) + str(byok.safe_dict()) + str(router.telemetry) + str(caught.value) + caplog.text
    assert key not in serialized
    assert "***redacted***" in str(caught.value)


def test_self_hosted_openai_compatible_registry_can_disable_official_priority():
    custom = FakeProvider("my_openai", "openai-compatible", default_model="self-hosted-model")
    claude = FakeProvider("claude_platform", "anthropic")
    vertex = FakeProvider("gcp_vertex", "vertex")
    router = ModelRouter(
        {"claude_platform": claude, "gcp_vertex": vertex, "my_openai": custom},
        provider_order=["my_openai"],
        official_cloud=False,
        ledger=SpendLedger(MemorySpendBackend(), user_rate_per_minute=100),
    )
    response = run(router.complete("fast", messages(), system_prefix="stable prefix", input_tokens=100))
    assert response.provider == "my_openai"
    assert response.model == "self-hosted-model"


def test_health_circuit_opens_after_repeated_retryable_failures():
    claude = FakeProvider(
        "claude_platform",
        "anthropic",
        error=ProviderError("claude_platform", "upstream unavailable", status_code=500, retryable=True),
    )
    vertex = FakeProvider("gcp_vertex", "vertex")
    router = router_with(claude, vertex, circuit_breaker_threshold=2, circuit_breaker_seconds=60)
    run(router.complete("fast", messages(), system_prefix="stable prefix", input_tokens=100))
    run(router.complete("fast", messages(), system_prefix="stable prefix", input_tokens=100))
    assert len(claude.calls) == 2
    run(router.complete("fast", messages(), system_prefix="stable prefix", input_tokens=100))
    assert len(claude.calls) == 2
    assert len(vertex.calls) == 3
    assert any(row.get("event") == "circuit_open" for row in router.telemetry)


def test_user_daily_limit_is_enforced_separately_from_site_breaker():
    claude = FakeProvider("claude_platform", "anthropic")
    vertex = FakeProvider("gcp_vertex", "vertex")
    router = ModelRouter(
        {"claude_platform": claude, "gcp_vertex": vertex},
        ledger=SpendLedger(MemorySpendBackend(), site_daily_limit_usd=2.0, user_daily_limit_usd=0.01, user_rate_per_minute=100),
        pricing={CLAUDE_HAIKU_MODEL: (1000.0, 0.0)},
    )
    with pytest.raises(BudgetExceededError) as caught:
        run(router.complete("fast", messages(), system_prefix="stable prefix", input_tokens=100))
    assert caught.value.kind == "user_daily_cost"


def test_multimodal_prefers_vertex_neover_fast_claude():
    from tripwright.platform.model_router import VERTEX_MULTIMODAL_MODEL
    claude = FakeProvider("claude_platform", "anthropic")
    vertex = FakeProvider("gcp_vertex", "vertex")
    router = router_with(claude, vertex)
    response = run(router.complete("multimodal", messages(), system_prefix="stable prefix", input_tokens=100))
    assert response.provider == "gcp_vertex"
    assert response.model == VERTEX_MULTIMODAL_MODEL
    assert claude.calls == []


def test_negative_token_counts_cannot_bypass_guardrail_or_ledger():
    router = router_with(FakeProvider("claude_platform", "anthropic"), FakeProvider("gcp_vertex", "vertex"))
    with pytest.raises(ValueError):
        run(router.complete("fast", messages(), system_prefix="stable prefix", input_tokens=-1))
    with pytest.raises(ValueError):
        run(router.complete("fast", messages(), system_prefix="stable prefix", input_tokens=1, max_output_tokens=0))


def test_provider_timeout_is_retryable_and_falls_back():
    claude = FakeProvider("claude_platform", "anthropic", error=TimeoutError("slow upstream"))
    vertex = FakeProvider("gcp_vertex", "vertex")
    router = router_with(claude, vertex)
    response = run(router.complete("fast", messages(), system_prefix="stable prefix", input_tokens=100))
    assert response.provider == "gcp_vertex"


def test_haiku_exact_85000_vs_85001_boundary_and_lying_caller_tokens():
    claude = FakeProvider("claude_platform", "anthropic")
    vertex = FakeProvider("gcp_vertex", "vertex")
    router = router_with(claude, vertex)
    at_limit = run(router.complete("fast", messages(), system_prefix="s", input_tokens=85_000))
    assert at_limit.model == CLAUDE_HAIKU_MODEL
    over_limit = run(router.complete("fast", messages(), system_prefix="s", input_tokens=85_001))
    assert over_limit.model == CLAUDE_SONNET_MODEL
    # Caller cannot bypass the 85k guardrail by self-reporting a tiny input_tokens
    huge = [{"role": "user", "content": "x" * 400_000}]
    estimated_upgrade = run(router.complete("fast", huge, system_prefix="s", input_tokens=10))
    assert estimated_upgrade.model == CLAUDE_SONNET_MODEL


def test_claude_credit_exhaustion_400_402_fallback_and_cache_token_billing_and_vertex_pricing():
    import httpx
    from tripwright.platform.model_router import (
        AnthropicMessagesProvider,
        DEFAULT_MODEL_PRICING,
        VertexAIProvider,
    )

    assert DEFAULT_MODEL_PRICING[VERTEX_FAST_MODEL] == (0.25, 1.50)

    def vok(_req):
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": "vertex-ok"}]}}],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
            },
        )

    for status, msg in (
        (400, "Your credit balance is too low to access the Anthropic API."),
        (402, "billing_error"),
    ):
        a_client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r, s=status, m=msg: httpx.Response(s, json={"type": "error", "error": {"message": m}}))
        )
        v_client = httpx.AsyncClient(transport=httpx.MockTransport(vok))
        router = ModelRouter(
            {
                "claude_platform": AnthropicMessagesProvider("sk-test", client=a_client),
                "gcp_vertex": VertexAIProvider(api_key="g-test", client=v_client),
            },
            ledger=SpendLedger(MemorySpendBackend(), site_daily_limit_usd=2.0, user_rate_per_minute=100),
        )
        resp = run(router.complete("fast", messages(), system_prefix="sys"))
        assert resp.provider == "gcp_vertex"
        assert resp.model == VERTEX_FAST_MODEL

    # 50k cache write tokens must be billed (1.25x input price), not near $0
    cache_client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={
                    "content": [{"type": "text", "text": "ok"}],
                    "usage": {
                        "input_tokens": 20,
                        "cache_creation_input_tokens": 50_000,
                        "cache_read_input_tokens": 10_000,
                        "output_tokens": 10,
                    },
                },
            )
        )
    )
    router = ModelRouter(
        {"claude_platform": AnthropicMessagesProvider("sk-test", client=cache_client)},
        ledger=SpendLedger(MemorySpendBackend(), site_daily_limit_usd=2.0, user_rate_per_minute=100),
    )
    resp = run(router.complete("fast", messages(), system_prefix="sys"))
    assert resp.cache_creation_input_tokens == 50_000
    assert resp.cache_read_input_tokens == 10_000
    price_in, price_out = DEFAULT_MODEL_PRICING[CLAUDE_HAIKU_MODEL]
    assert resp.cost_usd == pytest.approx((20 * price_in + 50_000 * price_in * 1.25 + 10_000 * price_in * 0.1 + 10 * price_out) / 1e6)


def test_byok_empty_key_private_url_vertex_header_and_traceback_redaction(monkeypatch, caplog):
    import io
    import logging
    import traceback
    import httpx
    from tripwright.platform.model_router import VertexAIProvider

    with pytest.raises(ValueError):
        ByokConfig("vertex", "")
    with pytest.raises(ValueError):
        ByokConfig("vertex", "   ")
    with pytest.raises(ValueError):
        ByokConfig("openai", "sk-123\n456")
    with pytest.raises(ValueError):
        ByokConfig("openai", "sk-123", base_url="http://169.254.169.254/latest/meta-data")
    with pytest.raises(ValueError):
        ByokConfig("openai", "sk-123", base_url="http://127.0.0.1:8080")

    # Vertex API key sent in x-goog-api-key header, never query string (INFO log stays clean)
    captured = []
    def mock_v(req):
        captured.append((str(req.url), req.headers.get("x-goog-api-key"), req.headers.get("authorization")))
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": "ok"}]}}],
                "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 2},
            },
        )
    monkeypatch.setenv("GOOGLE_ACCESS_TOKEN", "OFFICIAL-ENV-TOKEN")
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    root_log = logging.getLogger()
    root_log.addHandler(handler)
    old_level = root_log.level
    root_log.setLevel(logging.INFO)
    try:
        secret = "AIza-USER-SECRET-HEADER-999"
        v_provider = VertexAIProvider(api_key=secret, access_token="", client=httpx.AsyncClient(transport=httpx.MockTransport(mock_v)))
        router = ModelRouter({}, byok_provider_factory=lambda _c: v_provider)
        resp = run(router.complete("fast", messages(), system_prefix="sys", byok=ByokConfig("vertex", secret)))
        assert resp.text == "ok"
        assert captured[0][1] == secret
        assert captured[0][2] is None
        assert secret not in captured[0][0]
        assert secret not in buf.getvalue()
    finally:
        root_log.removeHandler(handler)
        root_log.setLevel(old_level)

    # Cause chain / traceback must never expose secret
    secret_cause = "sk-CAUSE-" + "LEAK-789"
    class BoomProvider:
        name = "byok_custom"
        vendor = "anthropic"
        api_key = secret_cause
        def configured(self): return True
        async def complete(self, _req): raise RuntimeError("boom key=" + secret_cause)

    router = ModelRouter({}, byok_provider_factory=lambda _c: BoomProvider())
    cfg = ByokConfig("anthropic", secret_cause)
    with pytest.raises(ProviderError) as exc_info:
        run(router.complete("fast", messages(), system_prefix="sys", byok=cfg))
    tb = "".join(traceback.format_exception(exc_info.value))
    assert secret_cause not in str(exc_info.value)
    assert secret_cause not in tb


def test_r2_byok_ssrf_encoded_ips_cgnat_and_extra_headers_redaction():
    import httpx
    from tripwright.platform.model_router import OpenAICompatibleProvider

    for bad_url in (
        "https://127.1/v1",
        "https://2130706433/v1",
        "https://0x7f000001/v1",
        "https://100.64.0.1/v1",
    ):
        with pytest.raises(ValueError):
            ByokConfig("openai", "sk-fiktiv-test-999", base_url=bad_url)

    hdr_secret = "x-custom-secret-token-987654"
    def echo_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"upstream failed with header={hdr_secret}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(echo_handler))
    prov = OpenAICompatibleProvider(
        "byok_openai_compatible",
        "https://api.example.com/v1",
        "sk-byok-key-12345",
        client=client,
        headers={"X-Custom-Auth": hdr_secret},
    )
    router = ModelRouter({}, byok_provider_factory=lambda _cfg: prov)
    with pytest.raises(ProviderError) as exc_info:
        run(
            router.complete(
                "fast",
                messages(),
                system_prefix="sys",
                byok=ByokConfig("openai", "sk-byok-key-12345", base_url="https://api.example.com/v1", extra_headers={"X-Custom-Auth": hdr_secret}),
            )
        )
    assert hdr_secret not in str(exc_info.value)
    assert "***redacted***" in str(exc_info.value)




class FakeRedis:
    def __init__(self):
        self.values = {}

    def get(self, key):
        return self.values.get(key)

    def incrbyfloat(self, key, amount):
        self.values[key] = float(self.values.get(key, 0)) + amount
        return self.values[key]

    def scan_iter(self, match):
        return (key for key in list(self.values) if key.startswith(match.removesuffix("*")))

    def delete(self, key):
        del self.values[key]


@pytest.mark.parametrize("kind", ["memory", "sqlite", "redis"])
def test_what_a_deleted_account_used_is_forgotten_and_its_last_answer_is_not_written_down(tmp_path, kind):
    backend = {"memory": MemorySpendBackend, "sqlite": lambda: SqliteSpendBackend(tmp_path / "spend.sqlite"),
               "redis": lambda: RedisSpendBackend(FakeRedis())}[kind]()
    ledger = SpendLedger(backend, user_daily_asks=1)
    with ledger.one_ask("usr_ab"):
        ledger.check_and_reserve("usr_ab", 0.5)
    with pytest.raises(ConnectionError), ledger.one_ask("usr_a"):
        receipt = ledger.check_and_reserve("usr_a", 0.5)
        ledger.erase("usr_a")
        ledger.settle(receipt, 0.2)
        raise ConnectionError
    day = ledger.keys("usr_a")[0].rsplit(":", 1)[1]
    assert [backend.get(f"user:usr_a:{what}:{day}") for what in ("cost", "asks")] == [0, 0]
    assert [backend.get(f"user:usr_ab:{what}:{day}") for what in ("cost", "asks")] == [0.5, 1]
    assert backend.get(f"site:cost:{day}") == pytest.approx(0.7)


def test_gemini_gets_the_same_conversation_as_claude_and_its_tool_call_comes_back_with_its_signature():
    """One lookup and the answer after it, with a picture: the caller writes it once, for either vendor."""
    import json

    import httpx
    from tripwright.platform.model_router import VertexAIProvider

    sent = []
    answers = [
        {"candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"text": "The picture names a café.", "thought": True},
            {"functionCall": {"name": "saved", "args": {"text": "Sperl"}}, "thoughtSignature": "sig-1"}]}}],
         "usageMetadata": {"promptTokenCount": 1000, "cachedContentTokenCount": 400, "candidatesTokenCount": 20, "thoughtsTokenCount": 80}},
        {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"days": 1}'}]}}], "usageMetadata": {"promptTokenCount": 10}},
        {"candidates": [{"finishReason": "SAFETY"}], "usageMetadata": {"promptTokenCount": 10}},
    ]

    def google(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=answers[len(sent) - 1])

    router = ModelRouter({"gcp_vertex": VertexAIProvider(api_key="g-test", client=httpx.AsyncClient(transport=httpx.MockTransport(google)))},
                         ledger=SpendLedger(MemorySpendBackend(), site_daily_limit_usd=2.0, user_rate_per_minute=100))
    schema = {"type": "object", "properties": {"days": {"type": "integer"}}, "required": ["days"]}
    shape = {"system_prefix": "sys", "effort": "low", "output_schema": schema,
             "tools": [{"name": "saved", "description": "look up", "input_schema": {"type": "object"}}]}
    asked = [{"role": "user", "content": [{"type": "image", "source": {"type": "base64", "media_type": "image/webp", "data": "QUJD" * 100_000}},
                                          {"type": "text", "text": "Plan one day"}]}]

    first = run(router.complete("multimodal", asked, **shape))
    call = first.content[0]
    assert (first.stop_reason, first.text, call["name"], call["input"]) == ("tool_use", "", "saved", {"text": "Sperl"})
    assert (first.input_tokens, first.cache_read_input_tokens, first.output_tokens) == (600, 400, 100)  # thinking is paid for too
    assert sent[0]["contents"][0]["parts"][0]["inlineData"]["mimeType"] == "image/webp"
    assert sent[0]["generationConfig"]["responseJsonSchema"] == schema
    assert sent[0]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}
    assert sent[0]["tools"][0]["functionDeclarations"][0]["parametersJsonSchema"] == {"type": "object"}

    asked += [{"role": "assistant", "content": first.content},
              {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call["id"], "content": "closed on Sunday"}]}]
    second = run(router.complete("multimodal", asked, **shape))
    assert (second.stop_reason, second.text) == ("end_turn", '{"days": 1}')
    model, result = sent[1]["contents"][1:]
    assert model == {"role": "model", "parts": [{"functionCall": {"name": "saved", "args": {"text": "Sperl"}}, "thoughtSignature": "sig-1"}]}
    assert result == {"role": "user", "parts": [{"functionResponse": {"name": "saved", "response": {"result": "closed on Sunday"}}}]}

    assert run(router.complete("multimodal", asked, **shape)).stop_reason == "refusal"


def test_a_request_that_broke_after_sending_may_be_charged_but_an_unsent_one_is_not():
    import httpx
    from tripwright.platform.model_router import _post

    request = httpx.Request("POST", "https://example.org")

    class Broken:
        def __init__(self, error):
            self.error = error
        async def post(self, *args, **kwargs):
            raise self.error

    with pytest.raises(AnswerLost):
        run(_post("claude_platform", Broken(httpx.DecodingError("bad gzip", request=request)), "https://example.org", {}, {}, 1.0, []))
    with pytest.raises(AnswerLost):
        run(_post("claude_platform", Broken(httpx.TooManyRedirects("too many", request=request)), "https://example.org", {}, {}, 1.0, []))
    with pytest.raises(ProviderUnavailable):
        run(_post("claude_platform", Broken(httpx.ConnectError("offline", request=request)), "https://example.org", {}, {}, 1.0, []))


def test_a_lost_answer_after_an_error_answer_keeps_its_reservation():
    claude = FakeProvider("claude_platform", "anthropic",
                          error=ProviderError("claude_platform", "server error", status_code=500, retryable=True))
    vertex = FakeProvider("gcp_vertex", "vertex", error=AnswerLost("gcp_vertex", "lost"))
    router = router_with(claude, vertex)
    with pytest.raises(AnswerLost):
        run(router.complete("fast", messages(), system_prefix="stable prefix", input_tokens=100))
    receipt, = router.ledger.backend.receipts()
    assert receipt["status"] == "reserved" and receipt["amount"] > 0
    assert router.ledger.run_total("") == pytest.approx(receipt["amount"])


def test_receipts_reserve_settle_refund_and_expire_in_the_ledger(tmp_path):
    backend = SqliteSpendBackend(tmp_path / "spend.sqlite")
    ledger = SpendLedger(backend, site_daily_limit_usd=2.0, account_daily_limit_usd=1.0, user_rate_per_minute=100)
    first = ledger.check_and_reserve("u1", 0.2, run="r1", run_limit_usd=0.4)
    assert ledger.run_questions("r1") == 1 and ledger.run_total("r1") == pytest.approx(0.2)
    ledger.settle(first, 0.1)
    assert ledger.run_total("r1") == pytest.approx(0.1)
    second = ledger.check_and_reserve("u1", 0.2, run="r1", run_limit_usd=0.4)
    ledger.refund(second)
    assert ledger.run_questions("r1") == 1
    with pytest.raises(BudgetExceededError) as caught:
        ledger.check_and_reserve("u1", 0.35, run="r1", run_limit_usd=0.4)
    assert caught.value.kind == "run_cost"
    with pytest.raises(TypeError):
        ledger.settle(first, 0.1, 0.2)
    with pytest.raises(TypeError):
        ledger.refund(first, now=None)
    with backend._lock:
        backend._conn.execute("UPDATE receipts SET at = at - ?", (3 * 86400,))
    ledger.expire()
    assert backend.receipts() == []
    backend.close()


def test_a_deleted_account_leaves_no_account_id_in_a_later_receipt(tmp_path):
    backend = SqliteSpendBackend(tmp_path / "spend.sqlite")
    ledger = SpendLedger(backend, site_daily_limit_usd=2.0, account_daily_limit_usd=1.0, user_rate_per_minute=100)
    ledger.erase("usr_gone")
    receipt = ledger.check_and_reserve("usr_gone", 0.2, run="r1")
    ledger.settle(receipt, 0.1)
    assert backend.get(ledger.keys("usr_gone")[1]) == pytest.approx(0.1)
    backend.close()
    data = b"".join(path.read_bytes() for path in tmp_path.glob("spend.sqlite*"))
    assert b"usr_gone" not in data
