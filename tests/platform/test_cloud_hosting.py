"""End-to-end Starlette TestClient suite for S2-B4:
official cloud short-link hosting, unified AuthPort & MCP OAuth 2.1 (2026-07-28),
Telegram initData verification, Account Linking + Merge-on-Auth, WeChat CopyBridge,
and strictly isolated /admin/health.

All people, trips, tokens, bot keys, cards, passports, and slugs here are 100% fictional."""
from __future__ import annotations

import hashlib
import hmac
import json
from urllib.parse import urlencode

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from tripwright.platform.auth import (
    AuthError,
    MemoryIdentityStore,
    OAuthConfig,
    SQLiteIdentityStore,
    UnifiedAuthService,
    compute_pkce_s256,
    verify_pkce_s256,
    verify_telegram_init_data,
)
from tripwright.platform.copy_bridge import (
    REPLY_BEGIN_MARKER,
    REPLY_END_MARKER,
    BridgePrivacyBlockedError,
    CopyBridge,
    export_prompt_bundle,
    parse_pasted_reply,
)
from tripwright.platform.hosting import (
    CloudHostingConfig,
    HostingError,
    HostingPrivacyBlockedError,
    ShortLinkRegistry,
    create_cloud_app,
    generate_slug,
    validate_slug,
)

BOT_TOKEN = "999000111:TEST_FIKTIV_BOT_TOKEN_DO_NOT_USE"
ADMIN_TOKEN = "admin-ops-fiktiv-token-2030-xyz"
ISSUER = "https://cloud.fiktiv.example"
RESOURCE = "https://cloud.fiktiv.example/mcp"
# Standard Luhn-valid test PAN (synthetic Visa test prefix, never a real card).
FAKE_LUHN_CARD = "4532 0151 1283 0366"
FAKE_PASSPORT = "护照号 E12345678"
FAKE_API_KEY = "sk-fiktiv0123456789abcdefghij"
FAKE_BOOKING_REF = "确认号 ZX93KD7"


class MutableClock:
    def __init__(self, start_ts: float = 1_900_000_000.0) -> None:
        self.now = start_ts

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def sign_telegram_init_data(fields: dict[str, object], bot_token: str = BOT_TOKEN) -> str:
    """Build a valid Telegram Mini App initData query string per official WebAppData HMAC-SHA256 spec."""
    encoded_fields: dict[str, str] = {}
    for key, val in fields.items():
        if isinstance(val, (dict, list)):
            encoded_fields[key] = json.dumps(val, separators=(",", ":"), ensure_ascii=False)
        else:
            encoded_fields[key] = str(val)
    data_check_string = "\n".join(f"{k}={encoded_fields[k]}" for k in sorted(encoded_fields))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    return urlencode([*encoded_fields.items(), ("hash", sig)])


def sample_trip_summary(trip_id: str = "2030-07-vienna-climb") -> dict:
    return {
        "trip_id": trip_id,
        "title": "维也纳抱石与美术馆三日（虚构）",
        "start": "2030-07-14",
        "end": "2030-07-16",
        "areas": ["Wien"],
        "travelers": "2 位成人",
        "constraints": ["偏好轻松节奏", "每天至少安排 1 次室内抱石或咖啡休息"],
        "days": [
            {"date": "2030-07-14", "title": "抵达与抱石馆热身", "highlights": ["Blockfabrik 虚构示例馆"]},
            {"date": "2030-07-15", "title": "美术馆与老城步行", "highlights": ["虚构美术馆", "示例咖啡馆"]},
        ],
        "open_questions": ["确认周日抱石馆早鸟票价"],
    }


def build_stack(
    *,
    store=None,
    clock: MutableClock | None = None,
    admin_token: str | None = None,
    trips_by_owner: dict[tuple[str, str], dict] | None = None,
    legacy_remote_app=None,
):
    clk = clock or MutableClock()
    oauth_cfg = OAuthConfig(issuer=ISSUER, resource_url=RESOURCE)
    auth = UnifiedAuthService(
        store=store or MemoryIdentityStore(),
        oauth_config=oauth_cfg,
        token_secret="test-signing-secret-fiktiv-32bytes!",
        clock=clk,
    )
    registry = ShortLinkRegistry(clock=clk)
    bridge = CopyBridge()
    trips = trips_by_owner if trips_by_owner is not None else {}

    def trip_provider(user_id: str, trip_id: str):
        return trips.get((user_id, trip_id))

    wechat_codes = {
        "wx-valid-js-code-01": "wx_openid_fiktiv_01",
    }

    config = CloudHostingConfig(
        oauth=oauth_cfg,
        telegram_bot_token=BOT_TOKEN,
        telegram_max_age_s=300,
        admin_token=admin_token,
        wechat_code_verifier=lambda code: wechat_codes.get(code, ""),
    )
    app = create_cloud_app(
        config,
        auth=auth,
        registry=registry,
        bridge=bridge,
        trip_summary_provider=trip_provider,
        ops_health_provider=lambda: {"db_backend": "memory-fiktiv", "pool_in_use": 1},
        legacy_remote_app=legacy_remote_app,
    )
    return app, auth, registry, bridge, trips, clk


# --- 1. MCP OAuth 2.1 (2026-07-28) 5-pitfall tests ---------------------------------------


def test_oauth_well_known_metadata_and_401_www_authenticate():
    app, _auth, _registry, _bridge, _trips, _clk = build_stack()
    client = TestClient(app)

    for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
        resp = client.get(path)
        assert resp.status_code == 200
        data = resp.json()
        assert data["resource"] == RESOURCE
        assert data["authorization_servers"] == [ISSUER]
        assert data["bearer_methods_supported"] == ["header"]
        assert "trip:read" in data["scopes_supported"]
        assert "trip:write" in data["scopes_supported"]

    as_resp = client.get("/.well-known/oauth-authorization-server")
    assert as_resp.status_code == 200
    as_data = as_resp.json()
    assert as_data["issuer"] == ISSUER
    assert as_data["code_challenge_methods_supported"] == ["S256"]
    assert as_data["client_id_metadata_document_supported"] is True
    assert as_data["authorization_response_iss_parameter_supported"] is True
    assert as_data["registration_endpoint"] == f"{ISSUER}/oauth/register"

    unauth = client.post("/api/v1/auth/link-code")
    assert unauth.status_code == 401
    www_auth = unauth.headers.get("www-authenticate", "")
    assert www_auth.startswith(
        f'Bearer resource_metadata="{ISSUER}/.well-known/oauth-protected-resource/mcp"'
    )


def test_oauth_pkce_s256_and_resource_binding_enforced():
    app, auth, _registry, _bridge, trips, _clk = build_stack()
    user = auth.authenticate_identity("oauth_mcp", "chatgpt-sub-fiktiv-01", display_name="Fiona Example")
    trips[(user.user_id, "2030-07-vienna-climb")] = sample_trip_summary()
    client = TestClient(app)

    verifier = "fiktiv-pkce-verifier-0123456789abcdefghijklmnopqrstuvwxyz"
    challenge = compute_pkce_s256(verifier)

    # Reject non-S256 PKCE methods (e.g. plain).
    with pytest.raises(AuthError) as plain_exc:
        verify_pkce_s256(verifier, verifier, method="plain")
    assert plain_exc.value.code == "invalid_pkce_method"

    with pytest.raises(AuthError) as create_plain_exc:
        auth.create_authorization_code(
            user_id=user.user_id,
            client_id="https://client.fiktiv.example/metadata.json",
            redirect_uri="https://client.fiktiv.example/cb",
            code_challenge=verifier,
            code_challenge_method="plain",
            resource=RESOURCE,
        )
    assert create_plain_exc.value.code == "invalid_pkce_method"

    code = auth.create_authorization_code(
        user_id=user.user_id,
        client_id="https://client.fiktiv.example/metadata.json",
        redirect_uri="https://client.fiktiv.example/cb",
        code_challenge=challenge,
        code_challenge_method="S256",
        resource=RESOURCE,
    )

    # Wrong PKCE verifier rejected.
    bad_pkce = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": "https://client.fiktiv.example/metadata.json",
            "redirect_uri": "https://client.fiktiv.example/cb",
            "code_verifier": "wrong-verifier-0123456789abcdefghijklmnopqrstuvwxyz",
            "resource": RESOURCE,
        },
    )
    assert bad_pkce.status_code == 400
    assert bad_pkce.json()["error"] == "invalid_pkce"

    # Resource mismatch at token endpoint rejected.
    bad_res = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": "https://client.fiktiv.example/metadata.json",
            "redirect_uri": "https://client.fiktiv.example/cb",
            "code_verifier": verifier,
            "resource": "https://other-service.fiktiv.example/mcp",
        },
    )
    assert bad_res.status_code == 400
    assert bad_res.json()["error"] == "resource_mismatch"

    # Correct PKCE S256 + matching resource succeeds.
    ok = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": "https://client.fiktiv.example/metadata.json",
            "redirect_uri": "https://client.fiktiv.example/cb",
            "code_verifier": verifier,
            "resource": RESOURCE,
        },
    )
    assert ok.status_code == 200
    access_token = ok.json()["access_token"]
    assert ok.json()["resource"] == RESOURCE

    # Authorization code cannot be replayed twice.
    replay = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": "https://client.fiktiv.example/metadata.json",
            "redirect_uri": "https://client.fiktiv.example/cb",
            "code_verifier": verifier,
            "resource": RESOURCE,
        },
    )
    assert replay.status_code == 400
    assert replay.json()["error"] == "invalid_grant"

    # Issued token works on protected endpoint.
    export_ok = client.get(
        "/api/v1/trips/2030-07-vienna-climb/bridge/export",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert export_ok.status_code == 200

    # Token minted for a DIFFERENT resource is rejected with 401 + WWW-Authenticate.
    wrong_aud_token = auth.issue_access_token(
        user.user_id,
        provider="oauth_mcp",
        resource="https://foreign-mcp.fiktiv.example/mcp",
    )
    rejected = client.get(
        "/api/v1/trips/2030-07-vienna-climb/bridge/export",
        headers={"Authorization": f"Bearer {wrong_aud_token}"},
    )
    assert rejected.status_code == 401
    assert rejected.json()["error"] == "resource_mismatch"
    assert f'resource_metadata="{ISSUER}/.well-known/oauth-protected-resource/mcp"' in rejected.headers["www-authenticate"]


# --- 2. Telegram Mini App initData HMAC-SHA256 verification ------------------------------


def test_telegram_init_data_valid_tampered_and_expired():
    clock = MutableClock(1_900_000_500.0)
    app, _auth, _registry, _bridge, _trips, _clk = build_stack(clock=clock)
    client = TestClient(app)

    valid_init_data = sign_telegram_init_data(
        {
            "auth_date": int(clock.now) - 30,
            "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
            "user": {"id": 88001234, "first_name": "Kasimir", "last_name": "Beispiel", "username": "kasimir_fiktiv"},
        }
    )

    resp = client.post("/api/v1/auth/telegram", json={"init_data": valid_init_data})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["user"]["display_name"] == "Kasimir Beispiel"
    assert payload["access_token"]

    # Tampered payload (change user id without re-signing) rejected.
    tampered = valid_init_data.replace("88001234", "88009999")
    bad_sig = client.post("/api/v1/auth/telegram", json={"init_data": tampered})
    assert bad_sig.status_code == 401
    assert bad_sig.json()["error"] == "invalid_signature"

    # Expired auth_date (> 300s) rejected even with valid signature.
    expired_init_data = sign_telegram_init_data(
        {
            "auth_date": int(clock.now) - 301,
            "user": {"id": 88001234, "first_name": "Kasimir"},
        }
    )
    expired = client.post("/api/v1/auth/telegram", json={"init_data": expired_init_data})
    assert expired.status_code == 401
    assert expired.json()["error"] == "expired_init_data"

    # Future clock-skew forgery (> 60s ahead) rejected.
    future_init_data = sign_telegram_init_data(
        {
            "auth_date": int(clock.now) + 120,
            "user": {"id": 88001234, "first_name": "Kasimir"},
        }
    )
    with pytest.raises(AuthError) as future_exc:
        verify_telegram_init_data(future_init_data, BOT_TOKEN, now_ts=int(clock.now))
    assert future_exc.value.code == "expired_init_data"

    # Duplicate query key parameter pollution rejected.
    with pytest.raises(AuthError) as dup_exc:
        verify_telegram_init_data(valid_init_data + "&auth_date=1900000499", BOT_TOKEN, now_ts=int(clock.now))
    assert dup_exc.value.code == "invalid_init_data"


# --- 3. Cross-Channel Account Linking & Merge-on-Auth (Memory + SQLite stores) -----------


@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_account_linking_single_use_and_merge_on_auth(store_kind: str, tmp_path):
    clock = MutableClock(1_900_001_000.0)
    store = MemoryIdentityStore() if store_kind == "memory" else SQLiteIdentityStore(tmp_path / "identity.sqlite3")
    try:
        app, auth, registry, bridge, _trips, _clk = build_stack(store=store, clock=clock)
        client = TestClient(app)

        # Step 1: ChatGPT OAuth user gets an account and issues a one-time 8-char link code.
        oauth_user = auth.authenticate_identity("oauth_mcp", "chatgpt-user-fiktiv-42", display_name="Fiona Example")
        oauth_token = auth.issue_access_token(oauth_user.user_id, provider="oauth_mcp", scopes=("trip:read", "trip:write"))

        code_resp = client.post("/api/v1/auth/link-code", headers={"Authorization": f"Bearer {oauth_token}"})
        assert code_resp.status_code == 201
        code = code_resp.json()["code"]
        assert len(code) == 8 and code.isupper() and code.isalnum()

        # Step 2: WeChat mini-app claims the code with verified js_code -> resolves to the EXACT SAME user_id.
        wx_claim = client.post(
            "/api/v1/auth/link-claim",
            json={"code": code, "provider": "wechat", "js_code": "wx-valid-js-code-01"},
        )
        assert wx_claim.status_code == 200
        assert wx_claim.json()["user"]["user_id"] == oauth_user.user_id
        providers = {ident["provider"] for ident in wx_claim.json()["identities"]}
        assert {"oauth_mcp", "wechat"} <= providers

        # Step 3: Re-using the consumed link code from Telegram MUST fail with 409.
        tg_init = sign_telegram_init_data(
            {"auth_date": int(clock.now) - 5, "user": {"id": 77112233, "first_name": "Fiona"}}
        )
        reuse_resp = client.post(
            "/api/v1/auth/link-claim",
            json={"code": code, "provider": "telegram", "init_data": tg_init},
        )
        assert reuse_resp.status_code == 409
        assert reuse_resp.json()["error"] == "link_code_consumed"

        # Step 4: Fresh code claimed by Telegram with valid signed init_data unifies all 3 channels.
        code2 = client.post("/api/v1/auth/link-code", headers={"Authorization": f"Bearer {oauth_token}"}).json()["code"]
        tg_claim = client.post(
            "/api/v1/auth/link-claim",
            json={"code": code2, "provider": "telegram", "init_data": tg_init},
        )
        assert tg_claim.status_code == 200
        assert tg_claim.json()["user"]["user_id"] == oauth_user.user_id
        assert {"oauth_mcp", "wechat", "telegram"} <= {i["provider"] for i in tg_claim.json()["identities"]}

        # Step 5: Expired link code fails with 410 (using verified magic_token ownership proof).
        code3 = client.post("/api/v1/auth/link-code", headers={"Authorization": f"Bearer {oauth_token}"}).json()["code"]
        magic_tok = auth.issue_magic_token("magic-fiktiv-99", ttl_s=1200)
        clock.advance(601)
        expired_claim = client.post(
            "/api/v1/auth/link-claim",
            json={"code": code3, "provider": "web_magic", "magic_token": magic_tok},
        )
        assert expired_claim.status_code == 410
        assert expired_claim.json()["error"] == "expired_link_code"

        # Step 6: Merge-on-Auth migrates anonymous guest's hosted short link & pending bridge draft idempotently.
        anon = auth.create_anonymous_user("anon-cookie-fiktiv-001")
        registry.register(
            trip_id="2030-07-vienna-climb",
            owner_user_id=anon.user_id,
            html_content="<html><body><h1>Draft Climb Plan</h1></body></html>",
            slug="anon-draft-7k2m",
        )
        bridge.record_import(anon.user_id, "2030-07-vienna-climb", "想增加一家周日营业的维也纳抱石馆")

        guest = {"anon_user_id": anon.user_id, "anon_session_token": auth.issue_anonymous_proof(anon.user_id)}
        first_merge = client.post(
            "/api/v1/auth/merge",
            headers={"Authorization": f"Bearer {oauth_token}"},
            json=guest,
        )
        assert first_merge.status_code == 200
        m1 = first_merge.json()
        assert m1["merged"] is True and m1["already_merged"] is False
        assert m1["migrated_resources"] == 2
        assert registry.get("anon-draft-7k2m").owner_user_id == oauth_user.user_id
        assert len(bridge.list_pending(oauth_user.user_id, "2030-07-vienna-climb")) == 1

        # Second identical merge is strictly idempotent (no duplicate work, no error).
        second_merge = client.post(
            "/api/v1/auth/merge",
            headers={"Authorization": f"Bearer {oauth_token}"},
            json=guest,
        )
        assert second_merge.status_code == 200
        m2 = second_merge.json()
        assert m2["merged"] is False and m2["already_merged"] is True and m2["migrated_resources"] == 0

        # Attempting to merge the same anonymous account into a DIFFERENT user is blocked with 409.
        other_user = auth.authenticate_identity("oauth_mcp", "other-user-fiktiv-99")
        other_token = auth.issue_access_token(other_user.user_id, provider="oauth_mcp", scopes=("trip:read", "trip:write"))
        conflict_merge = client.post(
            "/api/v1/auth/merge",
            headers={"Authorization": f"Bearer {other_token}"},
            json=guest,
        )
        assert conflict_merge.status_code == 409
        assert conflict_merge.json()["error"] == "already_merged_elsewhere"
    finally:
        if hasattr(store, "close"):
            store.close()


# --- 4. Zero-Friction Short-Link Hosting /t/{slug} ---------------------------------------


def test_short_link_hosting_headers_passcode_expiry_revocation_and_privacy():
    clock = MutableClock(1_900_002_000.0)
    app, auth, registry, _bridge, _trips, _clk = build_stack(clock=clock)
    owner = auth.authenticate_identity("oauth_mcp", "owner-fiktiv-01")
    client = TestClient(app)

    # Memorable slug generation rules.
    pub_slug = generate_slug("Vienna Climb!", visibility="public")
    assert pub_slug.startswith("vienna-climb-") and len(pub_slug) <= 40
    assert validate_slug(pub_slug) == pub_slug

    unlisted_slug = generate_slug("Vienna Secret", visibility="unlisted")
    assert len(unlisted_slug) <= 40 and len(unlisted_slug.split("-")[-1]) >= 10

    with pytest.raises(HostingError) as weak_unlisted:
        registry.register(
            trip_id="t1",
            owner_user_id=owner.user_id,
            html_content="<html><body>Hi</body></html>",
            slug="short",
            visibility="unlisted",
        )
    assert weak_unlisted.value.code == "weak_unlisted_slug"

    # Public page renders cleanly with strict security headers and no unsafe-eval.
    pub_page = registry.register(
        trip_id="2030-07-vienna-climb",
        owner_user_id=owner.user_id,
        html_content="<!doctype html><html><body><h1>维也纳抱石攻略</h1></body></html>",
        slug="vienna-climb-7k2m",
        visibility="public",
    )
    pub_resp = client.get(f"/t/{pub_page.slug}")
    assert pub_resp.status_code == 200
    assert "维也纳抱石攻略" in pub_resp.text
    csp = pub_resp.headers["content-security-policy"]
    assert "unsafe-eval" not in csp
    assert "script-src 'self'" in csp
    assert pub_resp.headers["x-content-type-options"] == "nosniff"
    assert pub_resp.headers["referrer-policy"] == "no-referrer"
    assert "noindex" in pub_resp.headers["x-robots-tag"].lower()
    # Ensure zero internal ops metrics leak on user showcase page.
    assert "hosted_pages_active" not in pub_resp.text and "db_backend" not in pub_resp.text

    # Passcode-protected page stores only salted hash (never plaintext), rejects missing/wrong with 403, accepts right with 200.
    secret_code = "alps-2030-pass"
    protected = registry.register(
        trip_id="2030-07-vienna-climb",
        owner_user_id=owner.user_id,
        html_content="<html><body><h1>Private Boulder Notes</h1></body></html>",
        slug="vienna-locked-4m9p",
        visibility="passcode",
        passcode=secret_code,
    )
    assert protected.passcode_hash is not None
    assert secret_code not in protected.passcode_hash
    assert protected.passcode_hash.startswith(("scrypt$", "pbkdf2_sha256$"))

    no_pass = client.get(f"/t/{protected.slug}")
    assert no_pass.status_code == 403
    assert "Private Boulder Notes" not in no_pass.text

    wrong_pass = client.get(f"/t/{protected.slug}", headers={"X-TripWright-Passcode": "wrong-code"})
    assert wrong_pass.status_code == 403
    assert "Private Boulder Notes" not in wrong_pass.text

    right_pass_header = client.get(f"/t/{protected.slug}", headers={"X-TripWright-Passcode": secret_code})
    assert right_pass_header.status_code == 200
    assert "Private Boulder Notes" in right_pass_header.text

    right_pass_query = client.get(f"/t/{protected.slug}?passcode={secret_code}")
    assert right_pass_query.status_code == 200

    # Expiration -> 410 Gone.
    temp = registry.register(
        trip_id="2030-07-vienna-climb",
        owner_user_id=owner.user_id,
        html_content="<html><body>Temp Plan</body></html>",
        slug="vienna-temp-2a3b",
        visibility="public",
        ttl_s=60,
    )
    assert client.get(f"/t/{temp.slug}").status_code == 200
    clock.advance(61)
    expired_resp = client.get(f"/t/{temp.slug}")
    assert expired_resp.status_code == 410
    assert "Temp Plan" not in expired_resp.text

    # Immediate revocation -> 410 Gone.
    registry.revoke(pub_page.slug, owner_user_id=owner.user_id)
    revoked_resp = client.get(f"/t/{pub_page.slug}")
    assert revoked_resp.status_code == 410

    # Invalid slug characters rejected as 404.
    assert client.get("/t/BAD_SLUG!").status_code == 404

    # Privacy-sensitive HTML blocked BEFORE publication and sensitive value never echoed.
    for sensitive in (FAKE_API_KEY, FAKE_LUHN_CARD, FAKE_PASSPORT, FAKE_BOOKING_REF):
        with pytest.raises(HostingPrivacyBlockedError) as priv_exc:
            registry.register(
                trip_id="2030-07-vienna-climb",
                owner_user_id=owner.user_id,
                html_content=f"<html><body>Leak: {sensitive}</body></html>",
                slug="should-not-publish-1234",
            )
        assert sensitive not in str(priv_exc.value)
        assert registry.get("should-not-publish-1234") is None


# --- 5. Strictly Isolated /admin/health --------------------------------------------------


def test_admin_health_closed_when_unset_and_isolated_when_configured(monkeypatch):
    monkeypatch.delenv("TRIPWRIGHT_ADMIN_TOKEN", raising=False)
    app, auth, registry, _bridge, _trips, _clk = build_stack(admin_token=None)
    client = TestClient(app)

    # Unconfigured env -> 404 completely hidden.
    assert client.get("/admin/health").status_code == 404

    # Configure TRIPWRIGHT_ADMIN_TOKEN dynamically.
    monkeypatch.setenv("TRIPWRIGHT_ADMIN_TOKEN", ADMIN_TOKEN)
    assert client.get("/admin/health").status_code == 401
    assert client.get("/admin/health", headers={"Authorization": "Bearer wrong-admin-token"}).status_code == 401

    # Regular authenticated user OAuth JWT MUST NOT grant access to /admin/health.
    user = auth.authenticate_identity("oauth_mcp", "regular-user-fiktiv-01")
    user_jwt = auth.issue_access_token(user.user_id, provider="oauth_mcp")
    assert client.get("/admin/health", headers={"Authorization": f"Bearer {user_jwt}"}).status_code == 401

    # Valid admin Bearer token succeeds and exposes ops metrics cleanly.
    registry.register(
        trip_id="2030-07-vienna-climb",
        owner_user_id=user.user_id,
        html_content="<html><body>Clean Trip Page</body></html>",
        slug="clean-vienna-9a8b",
    )
    ok = client.get("/admin/health", headers={"Authorization": f"Bearer {ADMIN_TOKEN}"})
    assert ok.status_code == 200
    body = ok.json()
    assert body["status"] == "ok"
    assert body["metrics"]["hosted_pages_active"] == 1
    assert body["metrics"]["users_total"] == 1
    assert body["ops"]["db_backend"] == "memory-fiktiv"


# --- 6. CopyBridge Zero-AI Export / Import / Sanitize / Privacy Loop ---------------------


def test_copy_bridge_full_cycle_structured_fallback_sanitization_and_privacy():
    app, auth, _registry, _bridge, trips, _clk = build_stack()
    user = auth.authenticate_identity("wechat", "wx_fiktiv_climber_01", display_name="Odile Sample")
    other = auth.authenticate_identity("wechat", "wx_fiktiv_stranger_02", display_name="Stranger")
    trip_id = "2030-07-vienna-climb"
    trips[(user.user_id, trip_id)] = sample_trip_summary(trip_id)

    token = auth.issue_access_token(user.user_id, provider="wechat", scopes=("trip:read", "trip:write"))
    other_token = auth.issue_access_token(other.user_id, provider="wechat")
    client = TestClient(app)

    # Export works and embeds copy-friendly markers.
    exp = client.get(
        f"/api/v1/trips/{trip_id}/bridge/export",
        params={"question": "请推荐维也纳两家周日开门的抱石馆并对比交通", "lang": "zh"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert exp.status_code == 200
    exp_data = exp.json()
    assert REPLY_BEGIN_MARKER in exp_data["prompt_text"]
    assert REPLY_END_MARKER in exp_data["prompt_text"]
    assert "维也纳抱石与美术馆三日（虚构）" in exp_data["prompt_text"]
    assert exp_data["privacy_checked"] is True

    # Cross-user access rejected with 404.
    assert client.get(
        f"/api/v1/trips/{trip_id}/bridge/export",
        headers={"Authorization": f"Bearer {other_token}"},
    ).status_code == 404

    # Export blocks sensitive trip summaries before entering clipboard.
    leaky_summary = sample_trip_summary(trip_id)
    leaky_summary["constraints"].append(f"入住确认：{FAKE_BOOKING_REF}")
    with pytest.raises(BridgePrivacyBlockedError) as exp_priv:
        export_prompt_bundle(leaky_summary)
    assert FAKE_BOOKING_REF not in str(exp_priv.value)

    # Import 1: Structured JSON inside markers + chat prose -> pending_review, auto_applied=False.
    structured_reply = f"""
好的，这里给你整理了两家周日开放的维也纳虚构抱石馆建议：

{REPLY_BEGIN_MARKER}
```json
{{
  "trip_id": "{trip_id}",
  "summary": "推荐 Day 2 下午加一场室内抱石",
  "requirements": ["优先选地铁直达的抱石馆"],
  "todos": ["去官网核验周日 10:00 开门时间与单次票价"],
  "places": [{{"name": "Boulderhaus Beispiel", "note": "靠近 U3，适合初学与进阶"}}],
  "schedule_suggestions": [{{"day": "2030-07-15", "change": "15:00-17:30 插入抱石馆体验"}}]
}}
```
{REPLY_END_MARKER}
"""
    imp1 = client.post(
        f"/api/v1/trips/{trip_id}/bridge/import",
        headers={"Authorization": f"Bearer {token}"},
        json={"raw_text": structured_reply},
    )
    assert imp1.status_code == 201
    d1 = imp1.json()
    assert d1["mode"] == "structured_json"
    assert d1["status"] == "pending_review"
    assert d1["auto_applied"] is False
    kinds = [item["kind"] for item in d1["items"]]
    assert kinds == ["requirement", "verification_todo", "candidate_place", "schedule_suggestion"]
    assert all(item["status"] == "pending_review" for item in d1["items"])

    # Import 2: Structured YAML inside markers (including unquoted ISO date parsed as datetime.date).
    yaml_reply = f"""{REPLY_BEGIN_MARKER}
```yaml
trip_id: {trip_id}
summary: 周一早场备选方案
schedule_suggestions:
  - day: 2030-07-16
    change: 09:30 去咖啡馆后再去车站
```
{REPLY_END_MARKER}"""
    imp2 = client.post(
        f"/api/v1/trips/{trip_id}/bridge/import",
        headers={"Authorization": f"Bearer {token}"},
        json={"raw_text": yaml_reply},
    )
    assert imp2.status_code == 201
    d2 = imp2.json()
    assert d2["mode"] == "structured_yaml"
    assert d2["items"][0]["day"] == "2030-07-16"
    assert d2["auto_applied"] is False

    # Import 3: Plain natural language (no markers) -> graceful fallback to raw_note_requirement.
    natural_reply = "我查了一下，周日下午抱石馆人偏多，建议早上 10 点去，顺便在附近喝手冲咖啡。"
    imp3 = client.post(
        f"/api/v1/trips/{trip_id}/bridge/import",
        headers={"Authorization": f"Bearer {token}"},
        json={"raw_text": natural_reply},
    )
    assert imp3.status_code == 201
    d3 = imp3.json()
    assert d3["mode"] == "raw_note_fallback"
    assert d3["status"] == "pending_review"
    assert d3["auto_applied"] is False
    assert len(d3["items"]) == 1 and d3["items"][0]["kind"] == "raw_note_requirement"

    # Import 4: Script / HTML injection (both literal and JSON unicode-escaped) sanitized completely.
    xss_reply = (
        f'建议补充 <script>alert("xss")</script><img src=x onerror=alert(1)> 抱石装备清单\n'
        f"{REPLY_BEGIN_MARKER}\n"
        f'{{"trip_id": "{trip_id}", "summary": "带攀岩鞋\\u003cscript\\u003eevil()\\u003c/script\\u003e", '
        f'"requirements": ["javascript:alert(2) 准备镁粉袋"]}}\n'
        f"{REPLY_END_MARKER}"
    )
    imp4 = client.post(
        f"/api/v1/trips/{trip_id}/bridge/import",
        headers={"Authorization": f"Bearer {token}"},
        json={"raw_text": xss_reply},
    )
    assert imp4.status_code == 201
    d4 = imp4.json()
    serialized_d4 = json.dumps(d4, ensure_ascii=False).lower()
    assert "<script" not in serialized_d4
    assert "onerror=" not in serialized_d4
    assert "javascript:" not in serialized_d4
    assert "html_sanitized" in d4["warnings"]

    # Import 5: Pasted sensitive data (fake bank card / passport / API key / booking ref) blocked with 422.
    for sensitive in (FAKE_LUHN_CARD, FAKE_PASSPORT, FAKE_API_KEY, FAKE_BOOKING_REF):
        blocked = client.post(
            f"/api/v1/trips/{trip_id}/bridge/import",
            headers={"Authorization": f"Bearer {token}"},
            json={"raw_text": f"AI 回复顺带贴了：{sensitive}，请帮忙记下。"},
        )
        assert blocked.status_code == 422
        bdata = blocked.json()
        assert bdata["status"] == "blocked_privacy"
        assert bdata["items"] == []
        assert bdata["sanitized_text"] == ""
        assert bdata["auto_applied"] is False
        assert sensitive not in blocked.text

    # Pending queue only contains the 4 safe imports (never the 4 blocked ones).
    pending = client.get(
        f"/api/v1/trips/{trip_id}/bridge/pending",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert pending.status_code == 200
    assert len(pending.json()["pending"]) == 4

    # Malformed envelope JSON degrades gracefully without crashing.
    malformed = parse_pasted_reply(
        f"{REPLY_BEGIN_MARKER}\n{{not valid json or yaml: [[\n{REPLY_END_MARKER}",
        expected_trip_id=trip_id,
    )
    assert malformed.mode == "raw_note_fallback"
    assert "envelope_parse_fallback" in malformed.warnings
    assert malformed.auto_applied is False


# --- 7. Coexistence with legacy /mcp/<url_key> & /healthz --------------------------------


def test_cloud_routes_coexist_with_legacy_remote_app():
    legacy = Starlette(
        routes=[
            Route("/healthz", lambda _req: JSONResponse({"status": "ok", "mode": "legacy"})),
            Route("/mcp/{url_key:str}", lambda req: JSONResponse({"mcp": req.path_params["url_key"]})),
        ]
    )
    app, auth, registry, _bridge, _trips, _clk = build_stack(legacy_remote_app=legacy)
    owner = auth.authenticate_identity("oauth_mcp", "coexist-owner-01")
    registry.register(
        trip_id="2030-07-vienna-climb",
        owner_user_id=owner.user_id,
        html_content="<html><body>Cloud Short Page</body></html>",
        slug="coexist-vienna-5k6m",
    )
    client = TestClient(app)

    assert client.get("/healthz").json() == {"status": "ok", "mode": "legacy"}
    assert client.get("/mcp/legacy-secret-key-0123456789abcdef").json() == {"mcp": "legacy-secret-key-0123456789abcdef"}
    assert client.get("/t/coexist-vienna-5k6m").status_code == 200
    assert client.get("/.well-known/oauth-protected-resource").status_code == 200


# --- 8. Adversarial security & boundary probes -------------------------------------------


def test_access_token_defaults_to_read_only():
    app, auth, *_ = build_stack()
    user = auth.authenticate_identity("oauth_mcp", "reader-example")
    token = auth.issue_access_token(user_id=user.user_id)
    assert auth.verify_access_token(token).scopes == ("trip:read",)
    result = TestClient(app).post("/api/v1/auth/link-code", headers={"Authorization": f"Bearer {token}"})
    assert result.status_code == 403
    assert result.json()["error"] == "insufficient_scope"


def test_anonymous_proof_is_bound_to_guest_and_expires_before_merge():
    clock = MutableClock(1_900_005_000.0)
    _, auth, *_ = build_stack(clock=clock)
    target = auth.authenticate_identity("oauth_mcp", "guest-target").user_id
    guest = auth.create_anonymous_session()
    source = guest["anon_user_id"]
    proof = guest["anon_session_token"]
    assert auth.verify_access_token(guest["access_token"]).scopes == ("trip:read", "trip:write")
    forged = proof[:-1] + ("A" if proof[-1] != "A" else "B")
    expired = auth.issue_anonymous_proof(source, ttl_s=1)
    clock.advance(1)
    for token in (None, "", forged, expired, auth.create_anonymous_session()["anon_session_token"], guest["access_token"]):
        with pytest.raises(AuthError) as exc:
            auth.merge_anonymous_user(source, target, anon_session_token=token, require_proof=token is None)
        assert (exc.value.code, exc.value.status_code) == ("invalid_anonymous_proof", 403)
        assert auth.store.get_merged_target(source) is None
    assert auth.merge_anonymous_user(source, target, anon_session_token=proof, require_proof=True).merged
    assert auth.merge_anonymous(source, target, anon_session_token=proof).already_merged
    with pytest.raises(AuthError):
        auth.verify_access_token(guest["access_token"])


def test_token_forgery_expiry_scope_and_unsigned_telegram_claim_rejected():
    clock = MutableClock(1_900_005_000.0)
    app, auth, registry, _bridge, trips, _clk = build_stack(clock=clock)
    user = auth.authenticate_identity("oauth_mcp", "adv-user-fiktiv-01")
    trip_id = "2030-07-vienna-climb"
    trips[(user.user_id, trip_id)] = sample_trip_summary(trip_id)
    client = TestClient(app)

    # Forged alg=none JWT rejected with 401 + WWW-Authenticate.
    import base64

    none_hdr = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').rstrip(b"=").decode()
    none_pay = base64.urlsafe_b64encode(
        json.dumps({"iss": ISSUER, "sub": user.user_id, "aud": RESOURCE, "iat": int(clock.now), "exp": int(clock.now) + 999}).encode()
    ).rstrip(b"=").decode()
    forged = f"{none_hdr}.{none_pay}."
    forged_resp = client.post("/api/v1/auth/link-code", headers={"Authorization": f"Bearer {forged}"})
    assert forged_resp.status_code == 401
    assert "resource_metadata=" in forged_resp.headers["www-authenticate"]

    # Read-only scoped token can export but is blocked (403) from writing bridge imports.
    ro_token = auth.issue_access_token(user.user_id, scopes=("trip:read",))
    assert client.get(f"/api/v1/trips/{trip_id}/bridge/export", headers={"Authorization": f"Bearer {ro_token}"}).status_code == 200
    ro_write = client.post(
        f"/api/v1/trips/{trip_id}/bridge/import",
        headers={"Authorization": f"Bearer {ro_token}"},
        json={"raw_text": "新增偏好"},
    )
    assert ro_write.status_code == 403
    assert ro_write.json()["error"] == "insufficient_scope"

    # Expired token rejected with 401 + WWW-Authenticate.
    short_token = auth.issue_access_token(user.user_id, ttl_s=10)
    clock.advance(11)
    exp_resp = client.post("/api/v1/auth/link-code", headers={"Authorization": f"Bearer {short_token}"})
    assert exp_resp.status_code == 401
    assert exp_resp.json()["error"] == "expired_token"

    # Telegram link claim without signed init_data rejected when bot token is configured.
    fresh_token = auth.issue_access_token(user.user_id, scopes=("trip:read", "trip:write"))
    link_code = client.post("/api/v1/auth/link-code", headers={"Authorization": f"Bearer {fresh_token}"}).json()["code"]
    spoof_tg = client.post(
        "/api/v1/auth/link-claim",
        json={"code": link_code, "provider": "telegram", "external_id": "99887766"},
    )
    assert spoof_tg.status_code == 401
    assert spoof_tg.json()["error"] == "invalid_init_data"

    # Telegram login with anon_user_id automatically performs Merge-on-Auth and migrates hosted links.
    anon = auth.create_anonymous_user("anon-tg-merge-fiktiv")
    registry.register(
        trip_id=trip_id,
        owner_user_id=anon.user_id,
        html_content="<html><body>Anon TG Plan</body></html>",
        slug="anon-tg-plan-7k2m",
    )
    tg_init = sign_telegram_init_data(
        {"auth_date": int(clock.now) - 5, "user": {"id": 66554433, "first_name": "Lukas"}}
    )
    tg_login = client.post(
        "/api/v1/auth/telegram",
        json={"init_data": tg_init, "anon_user_id": anon.user_id, "anon_session_token": auth.issue_anonymous_proof(anon.user_id)},
    )
    assert tg_login.status_code == 200
    tg_uid = tg_login.json()["user"]["user_id"]
    assert tg_login.json()["merge_result"]["merged"] is True
    assert registry.get("anon-tg-plan-7k2m").owner_user_id == tg_uid

    # Existing Telegram user claiming ChatGPT's link code merges their hosted link into ChatGPT user_id.
    claim_ok = client.post(
        "/api/v1/auth/link-claim",
        json={"code": link_code, "provider": "telegram", "init_data": tg_init},
    )
    assert claim_ok.status_code == 200
    assert claim_ok.json()["user"]["user_id"] == user.user_id
    assert claim_ok.json()["merge_result"]["merged"] is True
    assert registry.get("anon-tg-plan-7k2m").owner_user_id == user.user_id


def test_copy_bridge_and_slug_adversarial_edge_cases():
    app, auth, registry, _bridge, trips, _clk = build_stack()
    user = auth.authenticate_identity("wechat", "wx_adv_01")
    other = auth.authenticate_identity("wechat", "wx_adv_02")
    trip_id = "2030-07-vienna-climb"
    leaky = sample_trip_summary(trip_id)
    leaky["constraints"].append(f"API key: {FAKE_API_KEY}")
    trips[(user.user_id, trip_id)] = leaky
    token = auth.issue_access_token(user.user_id, provider="wechat", scopes=("trip:read", "trip:write"))
    client = TestClient(app)

    # HTTP export blocks leaky summary with 422 and omits secret value.
    exp_blocked = client.get(
        f"/api/v1/trips/{trip_id}/bridge/export",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert exp_blocked.status_code == 422
    assert exp_blocked.json()["error"] == "privacy_blocked"
    assert FAKE_API_KEY not in exp_blocked.text

    # English bundle export works cleanly.
    en_bundle = export_prompt_bundle(sample_trip_summary(trip_id), user_question="Compare two gyms?", lang="en")
    assert "[TripWright Trip Context" in en_bundle.prompt_text
    assert "Compare two gyms?" in en_bundle.prompt_text

    # Nested script reconstruction attack stripped cleanly while preserving trailing plain text.
    nested = parse_pasted_reply("<scr<script></script>ipt>alert(1)</script> 保留这段正常行程建议", expected_trip_id=trip_id)
    assert "<script" not in nested.sanitized_text.lower()
    assert "保留这段正常行程建议" in nested.sanitized_text
    assert "html_sanitized" in nested.warnings

    # Unicode-escaped bank card smuggling inside JSON envelope caught and blocked.
    smuggled_card = (
        f"{REPLY_BEGIN_MARKER}\n"
        r'{"trip_id": "2030-07-vienna-climb", "summary": "\u0034\u0035\u0033\u0032 0151 1283 0366"}'
        f"\n{REPLY_END_MARKER}"
    )
    smuggled = parse_pasted_reply(smuggled_card, expected_trip_id=trip_id)
    assert smuggled.status == "blocked_privacy"
    assert smuggled.items == [] and smuggled.sanitized_text == ""
    assert any(cat == "bank card" for _, cat in smuggled.privacy_findings)

    # Empty & oversized inputs never crash.
    empty = parse_pasted_reply("   \n  ", expected_trip_id=trip_id)
    assert empty.items == [] and "empty_reply" in empty.warnings and empty.auto_applied is False

    huge = parse_pasted_reply("正常行程建议 " * 10_000, expected_trip_id=trip_id)
    assert "input_truncated" in huge.warnings and huge.auto_applied is False

    # Slug validation boundaries and non-owner revocation check.
    for bad_slug in ("", "a" * 41, "Upper-Case", "bad--dash", "-leading", "trailing-", "has_underscore"):
        with pytest.raises(HostingError) as slug_exc:
            validate_slug(bad_slug)
        assert slug_exc.value.code == "invalid_slug"

    with pytest.raises(HostingError) as no_pass_exc:
        registry.register(
            trip_id=trip_id,
            owner_user_id=user.user_id,
            html_content="<html><body>Locked</body></html>",
            slug="missing-pass-1234",
            visibility="passcode",
        )
    assert no_pass_exc.value.code == "passcode_required"

    page = registry.register(
        trip_id=trip_id,
        owner_user_id=user.user_id,
        html_content="<html><body>Owned Page</body></html>",
        slug="owned-page-5678",
    )
    with pytest.raises(HostingError) as revoke_exc:
        registry.revoke(page.slug, owner_user_id=other.user_id)
    assert revoke_exc.value.status_code == 403


def test_g1_account_takeover_via_unverified_link_claim_is_blocked_for_all_providers():
    for prov, ext in (
        ("wechat", "victim-openid"),
        ("web_magic", "victim@example.com"),
        ("oauth_mcp", "victim-sub"),
        ("telegram", "777"),
    ):
        for bot_tok in ((None, BOT_TOKEN) if prov == "telegram" else (BOT_TOKEN,)):
            auth = UnifiedAuthService(MemoryIdentityStore(), oauth_config=OAuthConfig(issuer=ISSUER, resource_url=RESOURCE))
            reg = ShortLinkRegistry()
            bridge = CopyBridge()
            cfg = CloudHostingConfig(oauth=auth.oauth_config, telegram_bot_token=bot_tok or "")
            app = create_cloud_app(cfg, auth=auth, registry=reg, bridge=bridge)
            client = TestClient(app)

            victim = auth.authenticate_identity(prov, ext, display_name="Victim")
            page = reg.register(trip_id="vt", owner_user_id=victim.user_id, html_content="<p>victim</p>")
            bridge.record_import(victim.user_id, "vt", "victim note")

            attacker = auth.authenticate_identity("wechat", "attacker")
            att_tok = auth.issue_access_token(attacker.user_id, scopes=("trip:read", "trip:write"))
            code = client.post("/api/v1/auth/link-code", headers={"Authorization": f"Bearer {att_tok}"}).json()["code"]

            resp = client.post("/api/v1/auth/link-claim", json={"code": code, "provider": prov, "external_id": ext})
            assert resp.status_code in (401, 503), f"Expected rejection for {prov} (bot={bot_tok}), got {resp.status_code}"
            assert reg.get(page.slug).owner_user_id == victim.user_id
            assert auth.authenticate_identity(prov, ext).user_id == victim.user_id
            assert client.get("/api/v1/trips/vt/bridge/pending", headers={"Authorization": f"Bearer {att_tok}"}).json()["pending"] == []


def test_g2_hosted_inline_script_uses_exact_sha256_csp_without_unsafe_inline():
    import base64
    app, auth, registry, _bridge, _trips, _clk = build_stack()
    owner = auth.authenticate_identity("oauth_mcp", "csp-owner")
    script_body = "window.__twReady = 42;"
    expected_hash = base64.b64encode(hashlib.sha256(script_body.encode("utf-8")).digest()).decode("ascii")
    html_doc = f'<!doctype html><html><body><script type="application/json">{{"a":1}}</script><script>{script_body}</script></body></html>'
    page = registry.register(trip_id="t", owner_user_id=owner.user_id, html_content=html_doc, slug="csp-island-1a2b")
    resp = TestClient(app).get(f"/t/{page.slug}")
    assert resp.status_code == 200
    csp = resp.headers["content-security-policy"]
    assert f"'sha256-{expected_hash}'" in csp
    assert "unsafe-eval" not in csp
    script_directive = next(p.strip() for p in csp.split(";") if p.strip().startswith("script-src"))
    assert "unsafe-inline" not in script_directive


def test_g13_oauth_dcr_authorize_and_refresh_token_rotation_end_to_end():
    clock = MutableClock(1_900_010_000.0)
    app, auth, _reg, _bridge, _trips, _clk = build_stack(clock=clock)
    client = TestClient(app)

    # 1. Dynamic client registration (/oauth/register)
    reg_resp = client.post(
        "/oauth/register",
        json={"client_name": "MCP Test Client", "redirect_uris": ["http://127.0.0.1:43210/callback"]},
    )
    assert reg_resp.status_code == 201
    client_id = reg_resp.json()["client_id"]
    assert client_id.startswith("twc_")

    # 2. Authorize (/oauth/authorize) with PKCE S256 & RFC 8707 resource
    user = auth.authenticate_identity("oauth_mcp", "oauth-e2e-user")
    session_tok = auth.issue_access_token(user.user_id, scopes=("trip:read", "trip:write"))
    verifier = "v" * 48
    challenge = compute_pkce_s256(verifier)
    auth_resp = client.get(
        "/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "http://127.0.0.1:43210/callback",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": RESOURCE,
            "state": "xyz99",
        },
        headers={"Authorization": f"Bearer {session_tok}", "Accept": "application/json"},
    )
    assert auth_resp.status_code == 200
    auth_data = auth_resp.json()
    assert auth_data["iss"] == ISSUER
    assert auth_data["state"] == "xyz99"
    code = auth_data["code"]

    # 3. Exchange authorization_code -> gets access_token + refresh_token
    tok_resp = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "redirect_uri": "http://127.0.0.1:43210/callback",
            "code_verifier": verifier,
            "resource": RESOURCE,
        },
    )
    assert tok_resp.status_code == 200
    tok_data = tok_resp.json()
    assert tok_data["access_token"] and tok_data["refresh_token"]

    # 4. Exchange refresh_token rotates cleanly; replaying old refresh_token fails
    ref_resp = client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": tok_data["refresh_token"],
            "client_id": client_id,
            "resource": RESOURCE,
        },
    )
    assert ref_resp.status_code == 200
    ref_data = ref_resp.json()
    assert ref_data["access_token"] != tok_data["access_token"]
    assert ref_data["refresh_token"] != tok_data["refresh_token"]

    replay_ref = client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "refresh_token": tok_data["refresh_token"], "client_id": client_id},
    )
    assert replay_ref.status_code == 400
    assert replay_ref.json()["error"] == "invalid_grant"


def test_jwt_signature_tampering_and_wrong_secret_rejected():
    import base64
    app, auth, _reg, _bridge, _trips, _clk = build_stack()
    user = auth.authenticate_identity("oauth_mcp", "sig-user")
    valid = auth.issue_access_token(user.user_id)
    hdr, pay, sig = valid.split(".")
    # Tamper payload sub without updating HMAC signature
    decoded_pay = json.loads(base64.urlsafe_b64decode(pay + "=="))
    decoded_pay["sub"] = "usr_forged_admin"
    tampered_pay = base64.urlsafe_b64encode(json.dumps(decoded_pay, separators=(",", ":")).encode()).rstrip(b"=").decode()
    tampered = f"{hdr}.{tampered_pay}.{sig}"
    assert TestClient(app).post("/api/v1/auth/link-code", headers={"Authorization": f"Bearer {tampered}"}).status_code == 401
    # Token signed by a different secret must be rejected
    other_auth = UnifiedAuthService(MemoryIdentityStore(), oauth_config=auth.oauth_config, token_secret="completely-different-secret!!")
    other_user = other_auth.authenticate_identity("oauth_mcp", "sig-user")
    wrong_sig = other_auth.issue_access_token(other_user.user_id)
    assert TestClient(app).post("/api/v1/auth/link-code", headers={"Authorization": f"Bearer {wrong_sig}"}).status_code == 401


def test_unlisted_entropy_passcode_rate_limit_legacy_lifespan_review_and_shared_sqlite_db(tmp_path):
    from contextlib import asynccontextmanager
    from tripwright.backends.sqlite import SQLiteStore

    # Shared SQLite DB file between SQLiteStore and SQLiteIdentityStore has 0 table collisions
    db_file = tmp_path / "shared.sqlite"
    sp = SQLiteStore(db_file)
    id_store = SQLiteIdentityStore(db_file)
    try:
        u = UnifiedAuthService(id_store).authenticate_identity("wechat", "wx-shared-1")
        assert id_store.get_user(u.user_id) is not None
        assert sp.backend_name == "sqlite"
        assert sp.all("canvases", "local") == []
    finally:
        id_store.close()
        sp.close()

    # Low-entropy unlisted custom slugs rejected
    reg = ShortLinkRegistry()
    for weak in ("my-vienna-trip", "aaaaaaaaaa", "1234567890"):
        with pytest.raises(HostingError) as exc:
            reg.register(trip_id="t", owner_user_id="u", html_content="<p>x</p>", slug=weak, visibility="unlisted")
        assert exc.value.code == "weak_unlisted_slug"

    # Passcode rate limit kicks in after 10 failures
    clock = MutableClock(1_900_020_000.0)
    app, auth, registry, bridge, _trips, _clk = build_stack(clock=clock)
    owner = auth.authenticate_identity("oauth_mcp", "rl-owner")
    pg = registry.register(trip_id="t", owner_user_id=owner.user_id, html_content="<p>secret</p>", visibility="passcode", passcode="9876")
    client = TestClient(app)
    statuses = [client.get(f"/t/{pg.slug}?passcode={i:04d}").status_code for i in range(15)]
    assert 429 in statuses

    # CopyBridge review endpoint approves pending item and clears queue
    tok = auth.issue_access_token(owner.user_id, scopes=("trip:read", "trip:write"))
    _, rec = bridge.record_import(owner.user_id, "t", "想加一天去逛博物馆")
    assert rec is not None
    rev = client.post(
        f"/api/v1/trips/t/bridge/pending/{rec.import_id}/review",
        headers={"Authorization": f"Bearer {tok}"},
        json={"decision": "approve"},
    )
    assert rev.status_code == 200 and rev.json()["status"] == "approved"
    assert bridge.list_pending(owner.user_id, "t") == []

    # Legacy remote_app lifespan runs when wrapped by create_cloud_app
    events = []
    @asynccontextmanager
    async def lf(_app):
        events.append("start")
        yield
        events.append("stop")
    legacy = Starlette(routes=[Route("/healthz", lambda _r: JSONResponse({"events": list(events)}))], lifespan=lf)
    wrapped = create_cloud_app(legacy_remote_app=legacy)
    with TestClient(wrapped) as lc:
        assert lc.get("/healthz").json() == {"events": ["start"]}
    assert events == ["start", "stop"]


def test_r2_browser_oauth_consent_scope_escalation_block_unregistered_client_passcode_and_unlisted_entropy():
    from urllib.parse import parse_qs, urlparse

    app, auth, registry, bridge, trips, _clk = build_stack()
    client = TestClient(app)

    # 1. DCR with client_secret_post returns client_secret and enforces it at /oauth/token
    reg = client.post(
        "/oauth/register",
        json={
            "client_name": "Browser MCP Client",
            "redirect_uris": ["http://127.0.0.1:41234/cb"],
            "token_endpoint_auth_method": "client_secret_post",
        },
    )
    assert reg.status_code == 201
    cid, csec = reg.json()["client_id"], reg.json()["client_secret"]
    assert csec.startswith("tws_")

    # Reject redirect_uri with fragment
    assert client.post("/oauth/register", json={"redirect_uris": ["https://x.example/cb#frag"]}).status_code == 400

    ver = "b" * 48
    q = {
        "response_type": "code",
        "client_id": cid,
        "redirect_uri": "http://127.0.0.1:41234/cb",
        "code_challenge": compute_pkce_s256(ver),
        "code_challenge_method": "S256",
        "resource": RESOURCE,
        "state": "st42",
        "scope": "trip:read trip:write",
    }

    # Unregistered client + foreign redirect blocked with 400
    assert (
        client.get("/oauth/authorize", params={**q, "client_id": "never-registered", "redirect_uri": "https://evil.example/cb"}, follow_redirects=False).status_code
        == 400
    )

    # Blocker 5: browser GET /oauth/authorize without Bearer returns 200 HTML sign-in & consent form
    consent = client.get("/oauth/authorize", params=q, follow_redirects=False)
    assert consent.status_code == 200 and "text/html" in consent.headers["content-type"]
    assert "Browser MCP Client" in consent.text and "magic_token" in consent.text

    # Deny redirects with error=access_denied
    deny = client.post("/oauth/authorize", data={**q, "action": "deny"}, follow_redirects=False)
    assert deny.status_code == 302 and "error=access_denied" in deny.headers["location"]

    # Approve via web_magic token -> 302 code -> /oauth/token (enforces client_secret) -> API works
    magic = auth.issue_magic_token("browser-oauth@example.com")
    approved = client.post("/oauth/authorize", data={**q, "magic_token": magic, "action": "approve"}, follow_redirects=False)
    assert approved.status_code == 302
    qs = parse_qs(urlparse(approved.headers["location"]).query)
    code = qs["code"][0]
    assert qs["iss"][0] == ISSUER and qs["state"][0] == "st42"

    assert (
        client.post(
            "/oauth/token",
            data={"grant_type": "authorization_code", "code": code, "client_id": cid, "redirect_uri": q["redirect_uri"], "code_verifier": ver, "resource": RESOURCE},
        ).status_code
        == 401
    )
    tok = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": cid,
            "client_secret": csec,
            "redirect_uri": q["redirect_uri"],
            "code_verifier": ver,
            "resource": RESOURCE,
        },
    )
    assert tok.status_code == 200
    at, rt1 = tok.json()["access_token"], tok.json()["refresh_token"]
    u_browser = auth.authenticate_identity("web_magic", "browser-oauth@example.com")
    trips[(u_browser.user_id, "t1")] = sample_trip_summary("t1")
    assert client.post("/api/v1/trips/t1/bridge/import", headers={"Authorization": f"Bearer {at}"}, json={"raw_text": "加一天看展"}).status_code == 201

    # Refresh token reuse revokes whole family
    r2 = client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": rt1, "client_id": cid, "client_secret": csec, "resource": RESOURCE})
    assert r2.status_code == 200
    rt2 = r2.json()["refresh_token"]
    assert client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": rt1, "client_id": cid, "client_secret": csec, "resource": RESOURCE}).status_code == 400
    assert client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": rt2, "client_id": cid, "client_secret": csec, "resource": RESOURCE}).status_code == 400

    # Blocker 6: read-only token cannot escalate to trip:write or unsupported scopes
    ro_user = auth.authenticate_identity("wechat", "ro-only-u")
    ro_tok = auth.issue_access_token(ro_user.user_id, scopes=("trip:read",))
    assert (
        client.get("/oauth/authorize", params={**q, "scope": "admin:all"}, headers={"Authorization": f"Bearer {ro_tok}", "Accept": "application/json"}).status_code
        == 400
    )
    esc = client.get("/oauth/authorize", params=q, headers={"Authorization": f"Bearer {ro_tok}", "Accept": "application/json"})
    assert esc.status_code == 403 and esc.json()["error"] == "insufficient_scope"
    esc_post = client.post("/oauth/authorize", data={**q, "session_token": ro_tok, "action": "approve"}, headers={"Accept": "application/json"})
    assert esc_post.status_code == 403 and esc_post.json()["error"] == "insufficient_scope"

    # Empty passcode visits do not consume failure rate-limit quota; guessable unlisted slugs rejected
    pg = registry.register(trip_id="t", owner_user_id=ro_user.user_id, html_content="<p>ok</p>", visibility="passcode", passcode="5678")
    assert all(client.get(f"/t/{pg.slug}").status_code == 403 for _ in range(12))
    assert client.get(f"/t/{pg.slug}?passcode=5678").status_code == 200

    for weak in ("vienna2026trip", "aaaaaabcde1"):
        with pytest.raises(HostingError) as w_exc:
            registry.register(trip_id="t", owner_user_id="u", html_content="<p>x</p>", slug=weak, visibility="unlisted")
        assert w_exc.value.code == "weak_unlisted_slug"


def test_r4_all_token_issuing_routes_enforce_privilege_attenuation():
    app, auth, _registry, _bridge, trips, _clk = build_stack()
    client = TestClient(app)

    u = auth.authenticate_identity("wechat", "ro-attenuation-user")
    trips[(u.user_id, "t1")] = sample_trip_summary("t1")
    ro_tok = auth.issue_access_token(u.user_id, scopes=("trip:read",))

    # Baseline: read-only token cannot write, issue link-code, or merge anonymous accounts
    assert client.post("/api/v1/trips/t1/bridge/import", headers={"Authorization": f"Bearer {ro_tok}"}, json={"raw_text": "x"}).status_code == 403

    # 1. Account-mutation guard: read-only token CANNOT mint link-code (blocks Bearer-merge & Telegram re-login escalation)
    lc_ro = client.post("/api/v1/auth/link-code", headers={"Authorization": f"Bearer {ro_tok}"})
    assert lc_ro.status_code == 403 and lc_ro.json()["error"] == "insufficient_scope"
    anon = auth.create_anonymous_user()
    mg_ro = client.post("/api/v1/auth/merge", headers={"Authorization": f"Bearer {ro_tok}"}, json={"anon_user_id": anon.user_id})
    assert mg_ro.status_code == 403 and mg_ro.json()["error"] == "insufficient_scope"

    # 2. Reverse side-door [R]/[R2]: attacker mints code with own rw token, claims with victim's read-only Bearer -> 403, no merge
    attacker = auth.authenticate_identity("wechat", "attacker-rev-user")
    att_rw = auth.issue_access_token(attacker.user_id, scopes=("trip:read", "trip:write"))
    _, victim_rec = _bridge.record_import(u.user_id, "t1", "受害者待审行程备注")
    assert victim_rec is not None
    lc_att = client.post("/api/v1/auth/link-code", headers={"Authorization": f"Bearer {att_rw}"})
    assert lc_att.status_code == 201
    cl_rev = client.post("/api/v1/auth/link-claim", headers={"Authorization": f"Bearer {ro_tok}"}, json={"code": lc_att.json()["code"]})
    assert cl_rev.status_code == 403 and cl_rev.json()["error"] == "insufficient_scope"
    # Victim identity & pending resource remain completely isolated from attacker
    assert auth.authenticate_identity("wechat", "ro-attenuation-user").user_id == u.user_id
    assert client.post(
        f"/api/v1/trips/t1/bridge/pending/{victim_rec.import_id}/review",
        headers={"Authorization": f"Bearer {att_rw}"},
        json={"decision": "reject"},
    ).status_code == 404
    assert len(_bridge.list_pending(u.user_id, "t1")) == 1

    # 3. Direct internal link-code capped at trip:read claimed via web_magic also stays capped at trip:read
    rec_ro = auth.issue_link_code(u.user_id, issuer_scopes=("trip:read",))
    magic = auth.issue_magic_token("ro-claimed@example.com")
    cl2 = client.post("/api/v1/auth/link-claim", json={"code": rec_ro.code, "provider": "web_magic", "magic_token": magic})
    assert cl2.status_code == 200
    tok2 = cl2.json()["access_token"]
    assert auth.verify_access_token(tok2).scopes == ("trip:read",)
    assert client.post("/api/v1/trips/t1/bridge/import", headers={"Authorization": f"Bearer {tok2}"}, json={"raw_text": "x"}).status_code == 403

    # 3. SQLiteIdentityStore persists issuer_scopes on LinkCodeRecord cleanly
    sql_store = SQLiteIdentityStore(":memory:")
    sql_auth = UnifiedAuthService(sql_store, oauth_config=OAuthConfig(issuer=ISSUER, resource_url=RESOURCE))
    su = sql_auth.authenticate_identity("wechat", "sql-ro")
    rec = sql_auth.issue_link_code(su.user_id, issuer_scopes=("trip:read",))
    assert sql_store.get_link_code(rec.code).issuer_scopes == ("trip:read",)
    sql_store.close()

    # 4. Browser POST with read-only session_token and text/html Accept renders HTML error page (403)
    reg = client.post("/oauth/register", json={"client_name": "Browser", "redirect_uris": ["http://127.0.0.1:45555/cb"]})
    cid = reg.json()["client_id"]
    ver = "c" * 48
    html_err = client.post(
        "/oauth/authorize",
        data={
            "response_type": "code",
            "client_id": cid,
            "redirect_uri": "http://127.0.0.1:45555/cb",
            "code_challenge": compute_pkce_s256(ver),
            "code_challenge_method": "S256",
            "resource": RESOURCE,
            "scope": "trip:read trip:write",
            "session_token": ro_tok,
            "action": "approve",
        },
        headers={"Accept": "text/html"},
        follow_redirects=False,
    )
    assert html_err.status_code == 403 and "text/html" in html_err.headers["content-type"]




