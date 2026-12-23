"""Telegram as this site sees it: signed launch data from the mini app, and messages sent to the bot.

https://core.telegram.org/bots/webapps and https://core.telegram.org/bots/api
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Any
from urllib.parse import parse_qsl, quote

from tripwright.platform import vendor_api
from tripwright.platform.auth import AuthError
from tripwright.platform.identity_providers import VerifiedExternalAccount
from tripwright.platform.locale import from_accept_language
from tripwright.platform.pages.text import speaker

WEB_CLIENT = "https://web.telegram.org"  # the only Telegram app that shows a mini app in a frame
WEBHOOK_PATH = "/telegram/webhook"
LINK_PATH = "/auth/link"
_START_WITH_CODE = re.compile(r"/start ([A-Z0-9]{8})")


def _refuse(message: str, code: str) -> AuthError:
    return AuthError(message, code=code, status_code=401)


class TelegramBot:
    api = "https://api.telegram.org"

    def __init__(self, token: str, *, max_age_s: int = 300) -> None:
        self._token = token
        self._max_age_s = max_age_s
        self._username: str | None = None

    def verify_launch(self, init_data: str, *, now: float) -> VerifiedExternalAccount:
        """Who opened the mini app. Launch data stays valid for ``max_age_s``; within it, the same data works again."""
        pairs = parse_qsl(init_data, keep_blank_values=True)
        fields = dict(pairs)
        if not pairs or len(fields) != len(pairs):
            raise _refuse("Missing or malformed Telegram launch data", "invalid_init_data")
        received = fields.pop("hash", "")
        signed = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
        key = hmac.digest(b"WebAppData", self._token.encode(), "sha256")
        if not hmac.compare_digest(hmac.digest(key, signed.encode(), "sha256").hex().encode(), received.encode()):
            raise _refuse("Telegram did not sign this launch data", "invalid_signature")
        try:
            age = int(now) - int(fields["auth_date"])
            user = json.loads(fields["user"])
            account_id = user["id"]
        except (KeyError, TypeError, ValueError):
            raise _refuse("Telegram launch data names no user or no time", "invalid_init_data") from None
        if not -60 <= age <= self._max_age_s:
            raise _refuse("Telegram launch data has expired", "expired_init_data")
        if type(account_id) is not int:
            raise _refuse("Telegram launch data names no user", "invalid_init_data")
        names = [str(user.get(part) or "").strip() for part in ("first_name", "last_name")]
        return VerifiedExternalAccount("telegram", str(account_id), " ".join(filter(None, names)) or str(user.get("username") or ""))

    def call(self, method: str, **params: Any) -> Any:
        """Call the Bot API. Raises RuntimeError with Telegram's own words when it refuses."""
        answer = vendor_api.call(f"{self.api}/bot{self._token}/{method}", params)
        if not answer.get("ok"):
            raise RuntimeError(f"Telegram refused {method}: {answer.get('description')}")
        return answer["result"]

    def username(self) -> str | None:
        """The bot's public name, asked for once. None while Telegram cannot be reached."""
        if self._username is None:
            try:
                self._username = self.call("getMe")["username"]
            except RuntimeError:
                return None
        return self._username

    @property
    def webhook_secret(self) -> str:
        """What Telegram sends along with each message. The server and the set-up command both derive it from the token."""
        return hmac.new(self._token.encode(), b"tripwright/telegram-webhook", hashlib.sha256).hexdigest()

    def reply_to(self, update: dict[str, Any], *, origin: str) -> dict[str, Any] | None:
        """The answer to a message: one button that opens the mini app. Telegram takes it as the webhook's own response."""
        message = update.get("message")
        chat = message.get("chat") if isinstance(message, dict) else None
        if not isinstance(chat, dict) or chat.get("type") != "private":
            return None
        text = str(message.get("text") or "")
        code = _START_WITH_CODE.fullmatch(text)
        link = f"{LINK_PATH}?code={code[1]}" if code else LINK_PATH if text == "/link" else ""
        say = speaker(from_accept_language((message.get("from") or {}).get("language_code")) or "en")
        kind = "bot.link" if link else "bot.trips"
        address = f"{origin}/app/" + (f"?next={quote(link, safe='')}" if link else "")
        return {
            "method": "sendMessage", "chat_id": chat.get("id"), "text": say(kind),
            "reply_markup": {"inline_keyboard": [[{"text": say(f"{kind}.open"), "web_app": {"url": address}}]]},
        }
