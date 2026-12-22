"""Server-rendered pages of the hosted site. Rendering only: no storage, no auth decisions."""
from __future__ import annotations

from html import escape

from tripwright.platform.locale import HTML_LANG


def render_consent(
    *,
    lang: str,
    client_name: str,
    redirect_host: str,
    scopes: tuple[str, ...],
    user_display: str,
    hidden_fields: dict[str, str],
) -> str:
    """Ask a signed-in user to let an AI app use their trips. Posts ``action=approve|deny`` back."""
    zh = lang == "zh"
    fields = "".join(f'<input type="hidden" name="{escape(k)}" value="{escape(v)}">' for k, v in hidden_fields.items())
    title = f"允许 {client_name} 使用你的行程？" if zh else f"Let {client_name} use your trips?"
    who = f"当前登录：{user_display}。完成后回到 {redirect_host}。" if zh else f"Signed in as {user_display}. You will return to {redirect_host}."
    allow, deny = ("允许", "拒绝") if zh else ("Allow", "Deny")
    return (
        f'<!doctype html><html lang="{HTML_LANG[lang]}"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)}</title></head>'
        f'<body><main><h1>{escape(title)}</h1><p>{escape(who)}</p><p>{escape(" ".join(scopes))}</p>'
        f'<form method="post" action="/oauth/authorize">{fields}'
        f'<button name="action" value="approve">{allow}</button><button name="action" value="deny">{deny}</button>'
        "</form></main></body></html>"
    )
