"""A request typed on the website, as a ledger record: how strong it is and whether it outlives the trip, read from its words.

An AI app reads the sentence and fills these in itself. The website has no model at this point, so it goes by plain
words and leaves the rest at "prefer, for this trip"; the sentence itself is always kept as written.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

from tripwright.genui.bridge import handle_turn
from tripwright.service import Tripwright

HEDGE = re.compile(r"最好|尽量|尽可能|希望|优先|if possible|ideally|preferably|would (?:like|love|prefer)|try to", re.I)
OPTIONAL = re.compile(r"有空(?:的话|就|再)|来得及(?:的话|就|再)|可有可无|顺路(?:的话|就|再)|if (?:there(?:'|’)?s|there is|we have) time|optional", re.I)
FORBID = re.compile(r"不要|不能|不可以|不许|不得|不去|不吃|不坐|不住|不想|千万别|(?<![特分区级性类])别(?!的|人|处|墅)|禁止|避免|拒绝|"
                    r"\b(?:never|no|not|don(?:'|’)?t|do not|avoid|can(?:'|’)?t|cannot|must not|without)\b", re.I)
MUST = re.compile(r"必须|(?<!不)一定|务必|只能|只要|只吃|只住|非.{1,8}不可|得有|要有|过敏|"
                  r"\b(?:must|always|only|need(?:s)?|has to|have to|required?|allerg\w*)\b", re.I)
# Said about the person rather than about this trip: the next trip asks whether it still holds.
LASTING = re.compile(r"以后|每次|一直|从来|从不|向来|过敏|忌口|素食|吃素|清真|轮椅|晕车|晕船|恐高|"
                     r"\b(?:always|never|every trip|from now on|allerg\w*|vegetarian|vegan|halal|kosher|wheelchair|(?:car|motion|sea)[- ]?sick)\b", re.I)


def strength(text: str) -> str:
    if OPTIONAL.search(text):
        return "optional"
    if HEDGE.search(text):
        return "prefer"
    if FORBID.search(text):
        return "forbid"
    return "must" if MUST.search(text) else "prefer"


def receive(service: Tripwright, ledger: str, message: str, items: list[dict[str, Any]], request_id: str | None = None,
            **more: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Take in a message together with the requests in it. Sent along, each is recorded whole; left alone, the engine picks
    only "remember this" out of the sentence. They come back for the change, so that one without other edits makes a version too."""
    turn = handle_turn(service, ledger, message, request_id, **({"record": {"items": items}} if items else {}), **more)
    return turn, [{**item, "source": {**item["source"], "event": turn["receipt"]["event_id"]}} for item in items]


def as_items(wants: list[str], *, day: str | None = None) -> list[dict[str, Any]]:
    """The requests as ledger items that quote the message they are sent along with."""
    items = []
    for want in dict.fromkeys(wants):
        how = strength(want)
        items.append({
            "kind": "constraint" if how in ("must", "forbid") else "preference",
            # The same sentence said twice is one request.
            "key": f"said:{hashlib.sha256(want.encode('utf-8')).hexdigest()[:12]}",
            "text": want, "quote": want, "subject": ["*"], "strength": how, "long_term": bool(LASTING.search(want)),
            "source": {"event": "this", "basis": "user_explicit"},
            **({"scope": {"start": day, "end": day}} if day else {}),
        })
    return items
