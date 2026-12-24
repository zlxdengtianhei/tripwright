"""WeChat's side of signing in from the mini program: redeem the code wx.login gave it.

https://developers.weixin.qq.com/miniprogram/dev/server/API/user-login/api_code2session.html
"""
from __future__ import annotations

import logging
from urllib.parse import urlencode

from tripwright.platform import vendor_api
from tripwright.platform.auth import AuthError
from tripwright.platform.identity_providers import VerifiedExternalAccount

# The code is wrong, was used before, or WeChat holds this person back: trying again takes a new wx.login.
_REFUSED = frozenset({40029, 40163, 40226})


class WeChatMiniProgram:
    api = "https://api.weixin.qq.com"

    def __init__(self, app_id: str, secret: str) -> None:
        self._app_id = app_id
        self._secret = secret

    def redeem(self, code: str) -> VerifiedExternalAccount:
        """Who called wx.login. Blocks on the network. The session key in the answer is not kept: nothing here needs it."""
        query = urlencode({"appid": self._app_id, "secret": self._secret, "js_code": code, "grant_type": "authorization_code"})
        try:
            answer = vendor_api.call(f"{self.api}/sns/jscode2session?{query}")
        except vendor_api.VendorUnavailable:
            raise AuthError("WeChat did not answer", code="provider_unavailable", status_code=502) from None
        openid, problem = answer.get("openid"), answer.get("errcode") or 0
        if isinstance(openid, str) and openid and not problem:
            # WeChat tells no name here, and the account page has to show something people recognize.
            return VerifiedExternalAccount("wechat", openid, "微信 WeChat")
        if problem in _REFUSED:
            raise AuthError("WeChat refused this sign-in code", code="provider_rejected", status_code=400)
        code = problem if isinstance(problem, int) else type(problem).__name__  # a text could say anything
        logging.getLogger(__name__).warning("WeChat code2Session failed with errcode %s", code)
        raise AuthError("WeChat cannot sign people in right now", code="provider_unavailable", status_code=502)
