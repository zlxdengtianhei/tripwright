"""Set the bot up in Telegram: menu button, descriptions, commands (Chinese and English) and where messages go.

    python -m tripwright.platform.telegram_setup            # apply; safe to run again
    python -m tripwright.platform.telegram_setup --dry-run  # print what would be sent

Run it where the site runs: it reads the same TRIPWRIGHT_TG_BOT_TOKEN(_FILE) and TRIPWRIGHT_PUBLIC_ORIGIN.
"""
from __future__ import annotations

import argparse
import json
import os
from typing import Any

from tripwright.platform.pages.text import speaker
from tripwright.platform.telegram import WEBHOOK_PATH, TelegramBot


def settings(bot: TelegramBot, origin: str) -> list[tuple[str, dict[str, Any]]]:
    """Every call, in order. English is what people see whose language has no text of its own."""
    calls: list[tuple[str, dict[str, Any]]] = []
    for lang, code in (("en", {}), ("zh", {"language_code": "zh"})):
        say = speaker(lang)
        calls += [
            ("setMyShortDescription", {"short_description": say("bot.about"), **code}),
            ("setMyDescription", {"description": say("bot.description"), **code}),
            ("setMyCommands", {"commands": [{"command": name, "description": say(f"bot.command.{name}")} for name in ("trips", "link")], **code}),
        ]
    # Telegram keeps one menu button text for everybody, so it is the product's name.
    calls.append(("setChatMenuButton", {"menu_button": {"type": "web_app", "text": "TripWright", "web_app": {"url": origin + "/app/"}}}))
    calls.append(("setWebhook", {"url": origin + WEBHOOK_PATH, "secret_token": bot.webhook_secret, "allowed_updates": ["message"]}))
    return calls


def main() -> None:
    from tripwright.platform.cloud_server import read_secret_env

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="print the calls without sending them")
    dry_run = parser.parse_args().dry_run
    token, origin = read_secret_env("TRIPWRIGHT_TG_BOT_TOKEN"), os.getenv("TRIPWRIGHT_PUBLIC_ORIGIN", "").rstrip("/")
    if not token or not origin.startswith("https://"):
        raise SystemExit("Set TRIPWRIGHT_TG_BOT_TOKEN(_FILE) and an https:// TRIPWRIGHT_PUBLIC_ORIGIN first.")
    bot = TelegramBot(token)
    for method, params in settings(bot, origin):
        shown = {name: "(secret)" if name == "secret_token" else value for name, value in params.items()}
        print(method, json.dumps(shown, ensure_ascii=False))
        if not dry_run:
            bot.call(method, **params)
    if not dry_run:
        print(f"Done: https://t.me/{bot.username()}")


if __name__ == "__main__":
    main()
