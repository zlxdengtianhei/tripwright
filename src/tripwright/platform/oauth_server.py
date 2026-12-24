"""Let an AI app use a signed-in person's trips: register the app, ask the person, exchange tokens, end its access.

Follows https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization
"""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import jwt
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import QueryParams
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from tripwright.platform.auth import AuthError, UnifiedAuthService, validate_resource_indicator
from tripwright.platform.locale import negotiate
from tripwright.platform.oauth_clients import AppClient, ClientDirectory
from tripwright.platform.oauth_login import OAuthLoginService, private_headers
from tripwright.platform.pages import Frame, account_name, render_consent, render_not_invited
from tripwright.platform.quota import TOKEN_CALLS

_NO_STORE = {"Cache-Control": "no-store"}
_MAX_BODY_BYTES = 16 * 1024
_CONSENT_TTL_S = 600
# RFC 6749 section 5.2 and RFC 8707 section 2: the only names clients know how to act on.
_STANDARD_ERRORS = {
    "invalid_pkce": "invalid_grant",
    "invalid_pkce_method": "invalid_request",
    "missing_resource": "invalid_target",
    "invalid_resource": "invalid_target",
    "resource_mismatch": "invalid_target",
}


@dataclass(frozen=True)
class _Ask:
    """One authorization request whose app and return address have been checked."""

    client: AppClient
    client_id: str
    redirect_uri: str
    state: str

    def answer(self, issuer: str, **fields: str) -> Response:
        target = urlsplit(self.redirect_uri)
        query = [*parse_qsl(target.query, keep_blank_values=True), *fields.items(), ("iss", issuer)]
        if self.state:
            query.append(("state", self.state))
        return RedirectResponse(target._replace(query=urlencode(query)).geturl(), status_code=303, headers=_NO_STORE)


def _consent_headers() -> dict[str, str]:
    # No form-action: browsers apply it to the redirect after the form, which must reach the app's own address.
    return {
        **private_headers(),
        "Content-Security-Policy": (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        ),
        "X-Frame-Options": "DENY",
    }


def _error(exc: AuthError) -> Response:
    return JSONResponse(
        {"error": _STANDARD_ERRORS.get(exc.code, exc.code), "error_description": str(exc)},
        status_code=exc.status_code, headers=_NO_STORE,
    )


async def _body(request: Request) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > _MAX_BODY_BYTES:
            raise AuthError("Request body is too large", code="invalid_request", status_code=413)
    return bytes(data)


async def _form(request: Request) -> dict[str, str]:
    return dict(parse_qsl((await _body(request)).decode("utf-8", "replace"), keep_blank_values=True))


def build_oauth_server_routes(
    auth: UnifiedAuthService,
    login: OAuthLoginService | None,
    *,
    limited: Callable[..., Any],
    clients: ClientDirectory | None = None,
) -> list[Route]:
    """Without ``login`` nobody can be asked for consent, so /oauth/authorize answers 503."""
    directory = clients or ClientDirectory(auth)
    issuer = auth.oauth_config.normalized_issuer
    consent_key = auth.derive_key("oauth-consent/v1")

    async def oauth_register(request: Request) -> Response:
        try:
            try:
                body = json.loads(await _body(request))
            except ValueError:
                body = None
            if not isinstance(body, dict) or not isinstance(body.get("redirect_uris"), list):
                raise AuthError("Expected a JSON object with redirect_uris", code="invalid_client_metadata", status_code=400)
            options = {
                name: [str(item) for item in body[name]]
                for name in ("grant_types", "response_types") if isinstance(body.get(name), list) and body[name]
            }
            client, secret = auth.register_client(
                client_name=str(body.get("client_name") or ""),
                redirect_uris=[str(uri) for uri in body["redirect_uris"]],
                token_endpoint_auth_method=str(body.get("token_endpoint_auth_method") or "none"),
                **options,
            )
        except AuthError as exc:
            return _error(exc)
        issued = {"client_secret": secret, "client_secret_expires_at": 0} if secret else {}
        return JSONResponse({**client.to_dict(), **issued}, status_code=201, headers=_NO_STORE)

    async def read_ask(params: QueryParams) -> _Ask:
        client_id, redirect_uri = params.get("client_id", ""), params.get("redirect_uri", "")
        client = await run_in_threadpool(directory.resolve, client_id, redirect_uri)
        return _Ask(client, client_id, redirect_uri, params.get("state", ""))

    def requested_scopes(params: QueryParams) -> tuple[str, ...]:
        """Check the rest of the request. Failures here are reported to the app, which is already known."""
        if params.get("response_type") != "code":
            raise AuthError("Only response_type=code is supported", code="unsupported_response_type", status_code=400)
        if params.get("code_challenge_method") != "S256" or not params.get("code_challenge"):
            raise AuthError("PKCE S256 code_challenge is required", code="invalid_request", status_code=400)
        validate_resource_indicator(params.get("resource"), auth.oauth_config.normalized_resource, status_code=400)
        return auth.derive_scopes(auth.oauth_config.scopes_supported, params.get("scope", "").split())

    async def authorize(request: Request) -> Response:
        if login is None:
            return _error(AuthError("Sign-in is not set up on this server", code="temporarily_unavailable", status_code=503))
        session = login.browser_session(request)
        user = auth.get_user(session.user_id) if session else None
        if session is None or user is None:
            here = f"/oauth/authorize?{request.url.query}"
            return RedirectResponse(f"/auth/login?{urlencode({'next': here})}", status_code=303, headers=private_headers())
        if not auth.may_connect_apps(user.user_id):
            return HTMLResponse(render_not_invited(Frame(negotiate(request))), 403, headers=_consent_headers())
        params = request.query_params
        try:
            ask = await read_ask(params)
        except AuthError as exc:
            return _error(exc)
        try:
            scopes = requested_scopes(params)
        except AuthError as exc:
            return ask.answer(issuer, error=_STANDARD_ERRORS.get(exc.code, exc.code), error_description=str(exc))
        ticket = jwt.encode(
            {"query": request.url.query, "session": session.jti, "exp": int(auth.now()) + _CONSENT_TTL_S},
            consent_key, algorithm="HS256",
        )
        page = render_consent(
            lang=negotiate(request),
            client_name=ask.client.display_name,
            redirect_host=urlsplit(ask.redirect_uri).hostname or "",
            scopes=scopes,
            user_display=account_name(Frame(negotiate(request)), auth.shown_name(user), [one.provider for one in auth.list_identities(user.user_id)]),
            hidden_fields={"request": ticket},
        )
        return HTMLResponse(page, headers=_consent_headers())

    async def decide(request: Request) -> Response:
        """The person answered. Only a page this server showed to this very session can produce a code."""
        if login is None:
            return _error(AuthError("Sign-in is not set up on this server", code="temporarily_unavailable", status_code=503))
        refused = login.check_same_origin(request)
        if refused is not None:
            return refused
        try:
            form = await _form(request)
            try:
                ticket = jwt.decode(form.get("request", ""), consent_key, algorithms=["HS256"],
                                    options={"verify_exp": False, "require": ["exp"]})
            except jwt.PyJWTError:
                raise AuthError("This form did not come from this server", code="invalid_request", status_code=400) from None
            session = login.browser_session(request)
            if session is None or session.jti != ticket["session"] or auth.now() > ticket["exp"]:
                return RedirectResponse(f"/oauth/authorize?{ticket['query']}", status_code=303, headers=private_headers())
            params = QueryParams(ticket["query"])
            ask = await read_ask(params)
            if form.get("action") == "deny" or not auth.may_connect_apps(session.user_id):
                return ask.answer(issuer, error="access_denied")
            if form.get("action") != "approve":
                raise AuthError("Choose allow or deny", code="invalid_request", status_code=400)
            code = auth.create_authorization_code(
                user_id=session.user_id,
                client_id=ask.client_id,
                redirect_uri=ask.redirect_uri,
                code_challenge=params["code_challenge"],
                code_challenge_method=params["code_challenge_method"],
                resource=params["resource"],
                scopes=requested_scopes(params),
                app_name=ask.client.own_name,
            )
        except AuthError as exc:
            return _error(exc)
        return ask.answer(issuer, code=code)

    async def oauth_token(request: Request) -> Response:
        try:
            form = await _form(request)
            shared = {
                "client_id": form.get("client_id", ""),
                "client_secret": form.get("client_secret") or None,
            }
            if form.get("grant_type") == "authorization_code":
                tokens = auth.exchange_authorization_code(
                    code=form.get("code", ""), redirect_uri=form.get("redirect_uri", ""),
                    code_verifier=form.get("code_verifier", ""), resource=form.get("resource", ""), **shared,
                )
            elif form.get("grant_type") == "refresh_token":
                tokens = auth.exchange_refresh_token(
                    refresh_token=form.get("refresh_token", ""), resource=form.get("resource") or None, **shared,
                )
            else:
                raise AuthError("Use authorization_code or refresh_token", code="unsupported_grant_type", status_code=400)
        except AuthError as exc:
            return _error(exc)
        return JSONResponse(tokens, headers=_NO_STORE)

    async def oauth_revoke(request: Request) -> Response:
        """RFC 7009: the app itself gives up its access."""
        try:
            form = await _form(request)
            if not form.get("token"):
                raise AuthError("Missing token", code="invalid_request", status_code=400)
            auth.revoke_token(form["token"], client_id=form.get("client_id", ""), client_secret=form.get("client_secret") or None)
        except AuthError as exc:
            return _error(exc)
        return Response(headers=_NO_STORE)

    async def disconnect(request: Request) -> Response:
        """The person ends an app's access. Needs the website session: an app must not be able to disconnect another."""
        if login is None:
            return _error(AuthError("Sign-in is not set up on this server", code="temporarily_unavailable", status_code=503))
        refused = login.check_same_origin(request)
        if refused is not None:
            return refused
        session = login.browser_session(request)
        if session is None:
            return RedirectResponse("/auth/login", status_code=303, headers=private_headers())
        try:
            ended = auth.disconnect_app(session.user_id, (await _form(request)).get("app", ""))
        except AuthError as exc:
            return _error(exc)
        return RedirectResponse("/account?disconnected=1#apps" if ended else "/account", status_code=303, headers=private_headers())

    return [
        Route("/oauth/register", limited(oauth_register, 20), methods=["POST"]),
        Route("/oauth/authorize", limited(authorize), methods=["GET"]),
        Route("/oauth/authorize", limited(decide), methods=["POST"]),
        Route("/oauth/token", limited(oauth_token, TOKEN_CALLS), methods=["POST"]),
        Route("/oauth/revoke", limited(oauth_revoke, TOKEN_CALLS), methods=["POST"]),
        Route("/auth/apps/disconnect", limited(disconnect), methods=["POST"]),
    ]
