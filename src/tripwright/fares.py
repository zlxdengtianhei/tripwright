"""How a host is told to look up and record prices, at the moment it answers a price question (2026-12-12).

Replays of six fare questions (18 cells a build, two builds): hosts called a connected fare tool (Kiwi.com) 49 and 53
times, recorded no price with `web_evidence type="fare"`, and guessed a room price with trivago connected. The researcher
role's fares section says all of it, but it reaches a host only when `flow.dispatch` names the researcher after a
propose, and no host proposed; one line at the end of `after_first_part` did not change it either (0 fare records in
both builds). So the steps travel where a host reads first: the server instructions (core.yaml, from the session's
start), and, for a message that asks about prices, a `fares` block right after `turn`'s `next`, with the arguments of
the recording call written out. `links` returns the same arguments.

Which message asks about prices, and which about a stay, is a word match, nothing more: the service calls no model
(principle 8). A miss costs the block, not the answer: the server instructions still say it. A stay question gets its
own steps first (`stay`), and a recorded fare comes back with a `cite` to copy after the price.
"""
from __future__ import annotations

import re

# Words of a price question: a price or budget, buying a ticket, a stay, a currency, or a fare site by name. Not a
# flight or a departure alone: "how do I get to my 10:05 flight" asks for a way, not for a price.
ASKS = re.compile(
    r"票价|价格|价钱|多少钱|便宜|预算|花费|费用|买票|订票|购票|机票|车票|火车票|大巴票|船票|订房|房价|酒店|住宿|旅馆|青旅|民宿|住一晚|住两晚|住几晚"
    r"|克朗|欧元|美元|英镑|€|£|\$|(?<![A-Za-z])(?-i:SEK|EUR|USD|GBP)(?![A-Za-z])"
    r"|(?<![A-Za-z])(?:prices?|fares?|tickets?|cheap(?:er|est)?|budget|how much|costs?|hotels?|hostels?|accommodation"
    r"|rooms? for|book(?:ing)? (?:a|the) (?:flight|train|bus|room|hotel)|skyscanner|kiwi\.com|omio|flixbus|booking\.com"
    r"|trivago|airbnb|hostelworld|vio|google flights)(?![A-Za-z])",
    re.IGNORECASE)


# Words of a stay question (2026-12-12): a night somewhere, a hotel or hostel, a room, a stay site by name. In 18
# replays a question that wanted a night in a city and its price got a block whose one step said flights and stays in
# one sentence; trivago was connected and called 0 times, and no room price was looked up or recorded. A stay
# question now gets its own steps first. "过夜巴士" (a night bus) and "过夜转机" (a night at an airport) are not stays.
STAYS = re.compile(
    r"住宿|酒店|宾馆|旅馆|旅店|青旅|民宿|客栈|订房|房价|住[一两二三四五六七八九十几\d]+[晚夜天]|住哪|过夜(?!巴士|大巴|车|火车|航班|转机)"
    r"|(?<![A-Za-z])(?:hotels?|hostels?|accommodation|lodging|guesthouse|b&b|airbnb|booking\.com|trivago|vio"
    r"|rooms? for|(?:a|one|two|three|\d+) nights? in|where to stay|place to stay|stay(?:ing)? (?:in|at) (?!the airport))"
    r"(?![A-Za-z])",
    re.IGNORECASE)


def asks(text: str | None) -> bool:
    """Whether a message's words ask about prices (tickets, stays, a budget, a fare site)."""
    return bool(ASKS.search(text or "")) or stays(text)


def stays(text: str | None) -> bool:
    """Whether a message's words ask about a stay: a night somewhere, a hotel, a room, a stay site."""
    return bool(STAYS.search(text or ""))


# The arguments of the one call that records a price; the host fills in the three angle-bracket values.
RECORD = dict(
    zh=dict(kind="web_evidence", arguments=dict(
        type="fare", read_from="connector", url="<比价工具给的订票链接；自己读的结果页就写它的网址、read_from 改 page>",
        quote="<带币种的那一行，照原样>", claim="<哪张票或哪间房、哪天、几个人>")),
    en=dict(kind="web_evidence", arguments=dict(
        type="fare", read_from="connector", url="<the booking link the fare tool gave; for a results page you read, its "
                                                "address, with read_from page>",
        quote="<the line with the price and its currency, as given>", claim="<which ticket or room, which day, for how many>")))

STEPS = dict(
    zh=["查价：机票用已连的比价工具（例：Kiwi.com 的 search-flight）；能开浏览器的（例：连着 Chrome）可以打开 "
        "Skyscanner、Booking 的结果页读价；都没有就用 query(kind='links') 给预填链接，让用户自己开。不自己估价。",
        "方案里要在哪里过夜（含为赶车、赶飞机多住一晚），那一晚也查房价：连着 trivago 就调 trivago-accommodation-search，"
        "没有就 query(kind='links', arguments={place, checkin, checkout, adults}) 给 Vio、Booking.com 链接。",
        "记价：写进回答的每个价格，写之前各记一条：query(kind='web_evidence', arguments=fares.record.arguments)，"
        "填好尖括号里的三项；几条可以同时发。记下的价 12 小时内有效。",
        "回答里每个价后面照抄记价返回的 cite（站点、查价时刻、链接）；没查到的价写“没查到”，不写估计值。"],
    en=["Look it up: flights with a connected fare tool (e.g. Kiwi.com's search-flight); a host that can open a browser "
        "(e.g. connected to Chrome) may open Skyscanner's or Booking's results page and read the price; with neither, "
        "give query(kind='links') prefilled links for the user to open. Never estimate a price.",
        "A night the plan needs somewhere (one more night to catch a bus or a flight too) is priced as well: with trivago "
        "connected, call trivago-accommodation-search; without it, query(kind='links', arguments={place, checkin, "
        "checkout, adults}) gives Vio and Booking.com links.",
        "Record it: each price you will quote, before you quote it, with query(kind='web_evidence', "
        "arguments=fares.record.arguments), its three angle-bracket values filled in; send several at once. A recorded "
        "fare is current for 12 hours.",
        "After each price in the answer, copy the `cite` its recording returned (site, time looked up, link); a price "
        "not found is said to be not found, not estimated."])

# A stay question's own steps, first in the block: the room search a host can call, the links call with the stay's
# fields to fill, and a recording call whose claim asks for the nights, guests and whether the price is a night's.
STAY = dict(
    zh=dict(
        do=["房价：连着 trivago 就先调它的 trivago-accommodation-search（城市、入住日、退房日、人数），挑两三家；没连 trivago "
            "就调 fares.stay.links（填好城市、入住、退房、人数）给 Vio、Booking.com 链接；能开浏览器的打开结果页读价。不自己估价。",
            "每个房价写之前用 fares.stay.record 记一条，claim 写清哪家、几号入住到几号退房、几个人、每晚价还是总价。",
            "回答里给两三个住宿选项，每个写价（每晚还是总价）并照抄记价返回的 cite；没查到写“没查到”。"],
        links=dict(kind="links", arguments=dict(place="<城市>", checkin="<入住日 YYYY-MM-DD>", checkout="<退房日 YYYY-MM-DD>",
                                                adults="<人数>")),
        record=dict(kind="web_evidence", arguments=dict(
            type="fare", read_from="connector", url="<trivago 给的订房链接；自己读的结果页就写它的网址、read_from 改 page>",
            quote="<带币种的那一行，照原样>", claim="<哪家、哪种房；YYYY-MM-DD 入住到 YYYY-MM-DD 退房；几个人；每晚价还是总价>"))),
    en=dict(
        do=["Room prices: with trivago connected, call its trivago-accommodation-search first (city, check-in, check-out, "
            "guests) and pick two or three; without it, call fares.stay.links (city, check-in, check-out, adults filled "
            "in) for Vio and Booking.com links; a host that can open a browser reads the results page. Never estimate.",
            "Record each room price before quoting it with fares.stay.record; its claim says which place, check-in to "
            "check-out dates, how many guests, and whether the price is a night's or the stay's.",
            "Give two or three places to stay, each with its price (a night's or the total) and the `cite` its recording "
            "returned; a price not found is said to be not found."],
        links=dict(kind="links", arguments=dict(place="<city>", checkin="<first night, YYYY-MM-DD>",
                                                checkout="<day the stay ends, YYYY-MM-DD>", adults="<guests>")),
        record=dict(kind="web_evidence", arguments=dict(
            type="fare", read_from="connector", url="<the booking link trivago gave; for a results page you read, its "
                                                    "address, with read_from page>",
            quote="<the line with the price and its currency, as given>",
            claim="<which place and room; check-in YYYY-MM-DD to check-out YYYY-MM-DD; guests; a night's or the total>"))))

# One sentence for `next`, where a host reads first; it points to the block and adds nothing the block lacks.
POINTER = dict(zh="这一问涉及价格：写价格之前照 fares 查价，每个价先用 fares.record 记一条。",
               en="This message asks about prices: before quoting one, look it up and record it as fares says.")
STAY_POINTER = dict(zh="这一问要住宿：先照 fares.stay 查房价（trivago，没有就用 fares.stay.links），每个价先用 fares.stay.record 记一条。",
                    en="This message asks about a stay: look the rooms up as fares.stay says (trivago, else fares.stay.links) "
                       "and record each price with fares.stay.record before quoting it.")


def pointer(language: str, text: str | None) -> str:
    """The sentence for `next`: the stay one for a stay question."""
    words = "en" if language == "en" else "zh"
    return (STAY_POINTER if stays(text) else POINTER)[words]


def block(language: str, text: str | None = None) -> dict:
    """The `fares` block of a turn that answers a price question; a stay question's own steps come first."""
    words = "en" if language == "en" else "zh"
    return dict(({"stay": STAY[words]} if stays(text) else {}), do=STEPS[words], record=RECORD[words])


def cite(evidence: dict, language: str, zone: str | None = None) -> str:
    """What follows a recorded price in the answer: the site, the time it was looked up (in the trip's zone when there
    is one, else UTC) and the link, in one piece the host copies (2026-12-12: about a third of the prices in 18
    replayed answers said where, when and with which link they were found)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    when = datetime.fromisoformat(str(evidence["fetched_at"]))
    try:
        when = when.astimezone(ZoneInfo(zone)) if zone else when
    except (KeyError, ValueError):
        pass  # an unknown zone keeps UTC
    stamp = when.strftime("%Y-%m-%d %H:%M ") + (when.tzname() or "UTC")
    site = str(evidence.get("source") or "").removeprefix("www.")
    return f"（{site}，{stamp} 查，{evidence.get('url')}）" if language != "en" else \
        f"({site}, looked up {stamp}, {evidence.get('url')})"
