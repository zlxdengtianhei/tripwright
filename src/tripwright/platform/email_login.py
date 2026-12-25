"""Signing in by email: ask for an address, send a code to it, and take the code back in the same browser."""
from __future__ import annotations

import binascii
import re
import secrets
from collections.abc import Callable
from dataclasses import replace
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from tripwright.platform import mail, pages
from tripwright.platform.auth import AuthError, TokenClaims, _b64url_decode, _b64url_encode
from tripwright.platform.email_codes import CODE_TTL_S, EmailCodes, EmailRefused, mailbox_of, read_address
from tripwright.platform.identity_providers import VerifiedExternalAccount
from tripwright.platform.locale import LANGUAGES, negotiate
from tripwright.platform.oauth_login import BROWSER_COOKIE_NAME, OAuthLoginService, private_headers, safe_next_path, sign_in_page
from tripwright.platform.quota import caller_address

PROVIDER = "email"
ADDRESS_COOKIE_NAME = "tw_signin_email"
_COOKIES_S = 3600  # longer than a code works, so the page can say that it ran out and send another


class EmailSignIn:
    def __init__(self, codes: EmailCodes, mailer: mail.SmtpMailer) -> None:
        self.codes, self.mailer = codes, mailer

    def send_code(self, address: str, *, browser: str, network: str, for_user: str, lang: str, site: str) -> None:
        """Blocks on the network."""
        domain = address.partition("@")[2]
        if not mail.domain_exists(domain):  # an email to nowhere comes back, and a mail service stops accounts with many of those
            raise EmailRefused("email_nowhere", domain=domain)
        try:
            with self.codes.sending(mailbox_of(address), browser=browser, network=network, for_user=for_user) as code:
                self.mailer.send(mail.Email(address, *pages.code_email(
                    lang, code=code, site=site, adding=bool(for_user), minutes=CODE_TTL_S // 60)))
        except mail.MailError:
            raise EmailRefused("email_not_sent", 502) from None


def build_email_routes(
    service: OAuthLoginService,
    by_email: EmailSignIn,
    *,
    limited: Callable[..., Any],
    frame: Callable[..., pages.Frame],
    show: Callable[[str, int], Response],
    is_unused: Callable[[str], bool],
) -> list[Route]:
    """``is_unused`` says whether an account holds nothing; adding an address that opens such an account joins it to this one."""

    def view(request: Request, path: str, query: dict[str, str], session: TokenClaims | None) -> pages.Frame:
        user = service.auth.get_user(session.user_id) if session else None
        switch = {lang: f"{path}?{urlencode({**query, 'lang': lang})}" for lang in LANGUAGES}
        return replace(frame(request, user_name=service.auth.shown_name(user) if user else None, path=path), switch=switch)

    def address_page(request: Request, next_path: str, session: TokenClaims | None, address: str = "", exc: AuthError | None = None) -> Response:
        """Where an address is typed: the sign-in page, or for someone signed in the page that adds one."""
        code, facts, status = (exc.code, getattr(exc, "facts", {}), exc.status_code) if exc else ("", {}, 200)
        if session is None:
            return show(sign_in_page(service, request, next_path=next_path, error=code, facts=facts, address=address), status)
        return show(pages.render_add_email(view(request, "/auth/email", {}, session), error=code, facts=facts, address=address), status)

    def code_page(request: Request, next_path: str, session: TokenClaims | None, address: str, exc: AuthError | None = None) -> Response:
        query = {"next": next_path, **({"link": "1"} if session else {})}
        others = [] if session else [label for _, label in service.outside_providers()]
        return show(pages.render_email_code(
            view(request, "/auth/email/code", query, session), address=address, next_path=next_path, adding=session is not None,
            minutes=CODE_TTL_S // 60, others=others, error=exc.code if exc else "", facts=getattr(exc, "facts", {}),
        ), exc.status_code if exc else 200)

    def with_page(action: Callable[..., Any]) -> Callable[..., Any]:
        """Read what both pages carry along. ``session`` is given only to someone who is adding an address to their account."""

        async def handler(request: Request) -> Response:
            fields = dict(request.query_params)
            if request.method == "POST":
                refused = service.check_same_origin(request)
                if refused is not None:
                    return refused
                fields = dict(parse_qsl((await request.body()).decode("utf-8", "replace")))
            adding = fields.get("link") == "1" or action is ask
            session = service.browser_session(request) if adding else None
            if adding and session is None:
                return RedirectResponse("/auth/login?next=%2Faccount", status_code=303, headers=private_headers())
            return await action(request, fields, safe_next_path(fields.get("next")), session)
        handler.__name__ = f"email_{action.__name__}"
        return handler

    async def ask(request: Request, _fields: dict[str, str], next_path: str, session: TokenClaims | None) -> Response:
        return address_page(request, next_path, session)

    async def send(request: Request, fields: dict[str, str], next_path: str, session: TokenClaims | None) -> Response:
        typed = fields.get("email", "")
        browser = request.cookies.get(BROWSER_COOKIE_NAME, "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", browser):
            browser = secrets.token_urlsafe(32)
        try:
            address = read_address(typed)
        except EmailRefused as exc:
            return address_page(request, next_path, session, typed, exc)
        try:
            await run_in_threadpool(
                by_email.send_code, address, browser=browser, network=caller_address(request), lang=negotiate(request),
                for_user=session.user_id if session else "", site=urlsplit(service.origin).netloc)
        except EmailRefused as exc:
            page = code_page if by_email.codes.is_waiting(mailbox_of(address), browser=browser) else address_page
            return page(request, next_path, session, address, exc)
        query = {"next": next_path, **({"link": "1"} if session else {})}
        response = RedirectResponse(f"/auth/email/code?{urlencode(query)}", status_code=303, headers=private_headers())
        for name, value in ((BROWSER_COOKIE_NAME, browser), (ADDRESS_COOKIE_NAME, _b64url_encode(address.encode()))):
            response.set_cookie(name, value, max_age=_COOKIES_S, path="/", httponly=True, secure=service.secure_cookies, samesite="lax")
        return response

    async def enter(request: Request, _fields: dict[str, str], next_path: str, session: TokenClaims | None) -> Response:
        address = _address_of(request)
        return code_page(request, next_path, session, address) if address else address_page(request, next_path, session)

    async def redeem(request: Request, fields: dict[str, str], next_path: str, session: TokenClaims | None) -> Response:
        address = _address_of(request)
        if not address:
            return address_page(request, next_path, session, exc=EmailRefused("email_code_expired"))
        mailbox, response = mailbox_of(address), RedirectResponse(next_path, status_code=303, headers=private_headers())
        try:
            by_email.codes.redeem(mailbox, fields.get("code", ""), browser=request.cookies.get(BROWSER_COOKIE_NAME, ""),
                                  for_user=session.user_id if session else "")
        except AuthError as exc:
            return code_page(request, next_path, session, address, exc)
        if session is None:
            service.keep_signed_in(response, service.admit(VerifiedExternalAccount(PROVIDER, mailbox, "")), PROVIDER)
        else:
            try:
                await run_in_threadpool(service.auth.link_identity, session.user_id, PROVIDER, mailbox, is_unused=is_unused)
            except AuthError as exc:
                return address_page(request, next_path, session, address, EmailRefused("email_taken", exc.status_code))
        response.delete_cookie(ADDRESS_COOKIE_NAME, path="/", httponly=True, secure=service.secure_cookies, samesite="lax")
        return response

    # Requests a minute from one network. Emails have limits of their own, which are lower and say what to do.
    return [
        Route("/auth/email", limited(with_page(ask)), methods=["GET"]),
        Route("/auth/email", limited(with_page(send), 30), methods=["POST"]),
        Route("/auth/email/code", limited(with_page(enter)), methods=["GET"]),
        Route("/auth/email/code", limited(with_page(redeem), 30), methods=["POST"]),
    ]


def _address_of(request: Request) -> str:
    """The address this browser asked with, or nothing. The cookie is the visitor's own, so it is read as if typed."""
    try:
        return read_address(_b64url_decode(request.cookies.get(ADDRESS_COOKIE_NAME, "")).decode("ascii"))
    except (EmailRefused, binascii.Error, UnicodeError):
        return ""
