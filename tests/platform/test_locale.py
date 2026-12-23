import pytest
from starlette.requests import Request

from tripwright.platform.locale import negotiate


def _request(accept="", query="", cookie=""):
    headers = [(b"accept-language", accept.encode())] if accept else []
    if cookie:
        headers.append((b"cookie", f"tw_lang={cookie}".encode()))
    return Request({"type": "http", "method": "GET", "path": "/", "query_string": query.encode(), "headers": headers})


@pytest.mark.parametrize("accept,expected", [
    ("zh-CN,zh;q=0.9,en;q=0.8", "zh"),
    ("zh-Hant-TW", "zh"),
    ("en-US,en;q=0.9,zh;q=0.8", "en"),
    ("sv-SE,sv;q=0.9,zh;q=0.4,en;q=0.3", "zh"),
    ("fr-FR,fr;q=0.9", "en"),
    ("zh;q=0,en;q=0.5", "en"),
    ("zh;q=oops", "en"),
    ("*", "en"),
    ("", "en"),
])
def test_browser_language(accept, expected):
    assert negotiate(_request(accept)) == expected


def test_explicit_choices_win_in_order():
    assert negotiate(_request("en-US", cookie="zh")) == "zh"
    assert negotiate(_request("zh-CN", query="lang=en", cookie="zh")) == "en"
    assert negotiate(_request("zh-CN", query="lang=xx", cookie="??")) == "zh"
