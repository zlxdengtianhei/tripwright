"""Mini apps on the hosted site: sign in with what the host app vouches for, and join that account to a website one.

Joining takes both sides. The website account shows a code; the other account, already signed in, enters it; then the
website account sees who did and agrees. A code alone joins nothing, so one read over a shoulder is useless.
"""
from __future__ import annotations

import hmac
import json
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qsl, urlencode

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from tripwright.platform import pages
from tripwright.platform.auth import AuthError, TokenClaims, UnifiedAuthService, User, refuse_app_token
from tripwright.platform.identity_providers import VerifiedExternalAccount
from tripwright.platform.locale import negotiate
from tripwright.platform.oauth_login import OAuthLoginService, private_headers, safe_next_path
from tripwright.platform.telegram import LINK_PATH, WEBHOOK_PATH, TelegramBot
from tripwright.platform.wechat import WeChatMiniProgram

_WAIT_S = "4"  # how often a page that waits for the other side looks again


def _error(exc: AuthError) -> Response:
    return JSONResponse({"error": exc.code, "detail": str(exc)}, exc.status_code, headers={"Cache-Control": "no-store"})


async def _json(request: Request) -> dict[str, Any]:
    try:
        body = json.loads(await request.body())
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise AuthError("Request body must be a JSON object", code="invalid_json", status_code=400)
    return body


def build_mini_app_routes(
    auth: UnifiedAuthService,
    login: OAuthLoginService | None,
    *,
    telegram: TelegramBot | None,
    wechat: WeChatMiniProgram | None,
    limited: Callable[..., Any],
    require_user: Callable[..., tuple[TokenClaims | None, Response | None]],
    frame: Callable[..., pages.Frame],
    show: Callable[..., Response],
) -> list[Route]:
    """``login`` is None on a site without browser sessions; Telegram then gets a token, as WeChat always does."""

    def admit(account: VerifiedExternalAccount) -> User:
        if login is not None:
            return login.admit(account)
        return auth.authenticate_identity(account.provider, account.external_id, display_name=account.display_name)

    def ways(user: User) -> list[str]:
        return [identity.provider for identity in auth.list_identities(user.user_id)]

    def called(user: User, view: pages.Frame) -> str:
        return pages.account_name(view, auth.shown_name(user), ways(user))

    def with_token(user: User, provider: str) -> Response:
        token = auth.issue_access_token(user.user_id, provider=provider, scopes=auth.oauth_config.scopes_supported)
        return JSONResponse({"user": user.to_dict(), "access_token": token, "token_type": "Bearer", "expires_in": auth.token_ttl_s},
                            headers={"Cache-Control": "no-store"})

    async def telegram_sign_in(request: Request) -> Response:
        """The mini app is the website in Telegram's window, so it is kept signed in the way a browser is."""
        if telegram is None:
            return JSONResponse({"error": "telegram_auth_not_configured"}, 503)
        if login is not None and (refused := login.check_same_origin(request)) is not None:
            return refused
        try:
            body = await _json(request)
            account = telegram.verify_launch(str(body.get("init_data") or ""), now=auth.now())
        except AuthError as exc:
            return _error(exc)
        user = await run_in_threadpool(admit, account)
        if login is None:
            return with_token(user, account.provider)
        response = JSONResponse({"user": user.to_dict(), "next": safe_next_path(body.get("next"))}, headers=private_headers())
        login.keep_signed_in(response, user, account.provider, framed=body.get("framed") is True)
        return response

    async def wechat_sign_in(request: Request) -> Response:
        """The mini program draws its own pages and has no cookies, so it holds a token."""
        if wechat is None:
            return JSONResponse({"error": "wechat_auth_not_configured"}, 503)
        try:
            code = str((await _json(request)).get("code") or "")
            if not code:
                raise AuthError("Missing code", code="provider_rejected", status_code=400)
            account = await run_in_threadpool(wechat.redeem, code)
        except AuthError as exc:
            return _error(exc)
        return with_token(await run_in_threadpool(admit, account), account.provider)

    async def telegram_message(request: Request) -> Response:
        sent = request.headers.get("x-telegram-bot-api-secret-token", "")
        if telegram is None or login is None or not hmac.compare_digest(sent.encode(), telegram.webhook_secret.encode()):
            return JSONResponse({"error": "not_found"}, 404)
        try:
            answer = telegram.reply_to(await _json(request), origin=login.origin,
                                       apps=auth.oauth_config.app_accounts is None)
        except AuthError as exc:
            return _error(exc)
        return JSONResponse(answer or {})

    async def claim_link(request: Request) -> Response:
        """For a mini app that draws its own pages: whose code is it, and with ``agree`` ask to be joined."""
        claims, refused = require_user(request, required_scopes=("trip:write",))
        if refused is not None:
            return refused
        assert claims is not None
        try:
            refuse_app_token(claims)
            body = await _json(request)
            code, agreed = str(body.get("code") or ""), body.get("agree") is True
            if agreed:
                owner = auth.claim_link_code(code, user_id=claims.user_id, provider=claims.provider)
            else:
                owner = auth.link_code_owner(code, asked_by=claims.user_id)
        except AuthError as exc:
            return _error(exc)
        return JSONResponse({"account": called(owner, pages.Frame(negotiate(request))), "waiting": agreed}, headers={"Cache-Control": "no-store"})

    def signed_in(action: Callable[..., Any]) -> Callable[..., Any]:
        async def handler(request: Request) -> Response:
            claims, refused = require_user(request, required_scopes=("trip:write",), html_redirect=True)
            if refused is not None:
                return refused
            user = auth.get_user(claims.user_id)
            view = frame(request, user_name=auth.shown_name(user), path=LINK_PATH)
            try:
                refuse_app_token(claims)
                return await action(request, claims, user, view)
            except AuthError as exc:
                return show(pages.render_link_entry(view, error=exc.code), exc.status_code)
        handler.__name__ = action.__name__
        return handler

    def to_page(**query: str) -> Response:
        return RedirectResponse(f"{LINK_PATH}?{urlencode(query)}", 303, headers=private_headers())

    async def new_link(request: Request, claims: TokenClaims, user: User, view: pages.Frame) -> Response:
        fields = dict(parse_qsl((await request.body()).decode("utf-8", "replace")))
        return to_page(code=auth.issue_link_code(user.user_id).code, to=fields.get("to", ""))

    async def link_page(request: Request, claims: TokenClaims, user: User, view: pages.Frame) -> Response:
        """One address for both sides; what it shows depends on who is looking."""
        code = request.query_params.get("code", "")
        if not code:
            return show(pages.render_link_entry(view))
        record = auth.read_link_code(code)
        owner, claimed = auth.get_user(record.user_id), auth.link_claimant(record)
        mine = owner is not None and owner.user_id == user.user_id
        if claimed is not None and claimed[1].user_id == user.user_id:
            if mine:  # both sides are one account now
                return RedirectResponse("/", 303, headers=private_headers())
            waiting = show(pages.render_link_sent(view, owner=called(owner, view)))
        elif mine and claimed is not None:
            return show(pages.render_link_confirm(view, code=record.code, provider=claimed[0], name=called(claimed[1], view)))
        elif mine:
            to = request.query_params.get("to", "")
            bot = await run_in_threadpool(telegram.username) if telegram is not None and to == "telegram" else None
            waiting = show(pages.render_link_code(view, code=record.code, to=to, bot=bot))
        else:
            owner = auth.link_code_owner(code, asked_by=user.user_id)
            return show(pages.render_link_offer(view, code=record.code, owner=called(owner, view), ways=ways(owner)))
        waiting.headers["Refresh"] = _WAIT_S
        return waiting

    async def answer_link(request: Request, claims: TokenClaims, user: User, view: pages.Frame) -> Response:
        fields = dict(parse_qsl((await request.body()).decode("utf-8", "replace")))
        code = fields.get("code", "")
        if fields.get("act") == "confirm":
            await run_in_threadpool(lambda: auth.confirm_link(code, user_id=user.user_id))
            return RedirectResponse("/", 303, headers=private_headers())
        auth.claim_link_code(code, user_id=user.user_id, provider=claims.provider)
        return to_page(code=code)

    routes = [
        Route("/api/v1/auth/telegram", limited(telegram_sign_in, 30), methods=["POST"]),
        Route("/api/v1/auth/wechat", limited(wechat_sign_in, 30), methods=["POST"]),
        Route("/api/v1/auth/link-claim", limited(claim_link, 20), methods=["POST"]),
    ]
    if login is not None:
        routes += [
            Route(WEBHOOK_PATH, telegram_message, methods=["POST"]),
            Route(LINK_PATH, limited(signed_in(link_page)), methods=["GET"]),
            Route(LINK_PATH, limited(signed_in(answer_link), 20), methods=["POST"]),
            Route(f"{LINK_PATH}/new", limited(signed_in(new_link), 20), methods=["POST"]),
        ]
    return routes
