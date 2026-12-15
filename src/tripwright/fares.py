"""How a host is told to look up and record prices, at the moment it answers a price question (2026-12-12).

Replays of six fare questions (18 cells a build, two builds): hosts called a connected fare tool (Kiwi.com) 49 and 53
times, recorded no price with `web_evidence type="fare"`, and guessed a room price with trivago connected. The researcher
role's fares section says all of it, but it reaches a host only when `flow.dispatch` names the researcher after a
propose, and no host proposed; one line at the end of `after_first_part` did not change it either (0 fare records in
both builds). So the steps travel where a host reads first: the server instructions (core.yaml, from the session's
start), and, for a message that asks about prices, a `fares` block right after `turn`'s `next`, with the arguments of
the recording call written out. `links` returns the same arguments.

Which message asks about prices is a word match, nothing more: the service calls no model (principle 8). A miss costs
the block, not the answer: the server instructions still say it. A recorded fare comes back with a `cite` to copy after
the price (2026-12-12).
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


def asks(text: str | None) -> bool:
    """Whether a message's words ask about prices (tickets, stays, a budget, a fare site)."""
    return bool(ASKS.search(text or ""))


# The arguments of the one call that records a price; the host fills in the three angle-bracket values.
RECORD = dict(
    zh=dict(kind="web_evidence", arguments=dict(
        type="fare", read_from="connector", url="<比价工具给的订票链接（Virail 的 bookingUrl、OUIGO 的 deepLink）；自己读的结果页就写它的网址、read_from 改 page>",
        quote="<带币种的那一行，照原样>", claim="<哪张票或哪间房、哪天、几个人>")),
    en=dict(kind="web_evidence", arguments=dict(
        type="fare", read_from="connector", url="<the booking link the fare tool gave (Virail's bookingUrl, OUIGO's "
                                                "deepLink); for a results page you read, its address, with read_from page>",
        quote="<the line with the price and its currency, as given>", claim="<which ticket or room, which day, for how many>")))

# Virail's connector (https://virail.ai/mcp) prices trains and buses. In tries on 2026-12-15 with invented 2027 trips,
# four of five first searches broke off after about 10 s and came back when sent again; in a replay with this line,
# 3 of 4 broken searches were sent again and answered. Two more traps seen in those tries (a German city name read as
# another town, options with price 0) are left out (principle 4): in the replay arm without any hint, hosts recorded no
# price-0 option and three German names were read right. docs/DATA_SOURCES.md keeps all three. The service calls none
# of it (it calls no fare tool for the host).
VIRAIL = dict(
    zh="用 Virail 时：第一次查询断了，等 15—20 秒原样重试一次。",
    en="With Virail: if the first search breaks off, wait 15–20 seconds and send it again unchanged.")

# What a ground leg of `links` adds: the host knows its own tools, so the hint names the tool and holds only when it is
# there; a host without Virail reads it as not about it and opens the pages.
GROUND_FIRST = dict(zh="宿主工具里有 Virail 的 search_transport 时，先用它查这段的价。",
                    en="If Virail's search_transport is among your tools, price this leg with it first.")

STEPS = dict(
    zh=["查价：机票用已连的比价工具（例：Kiwi.com 的 search-flight），火车、大巴用已连的 Virail 的 search_transport（法国 OUIGO 线也可用 OUIGO 的 "
        "journey_search），住宿用 trivago、Booking.com 这类（要过夜的段也查房价）；能开浏览器的（例：连着 Chrome）可以打开 "
        "Skyscanner、Booking 的结果页读价；都没有就用 query(kind='links') 给预填链接，让用户自己开。不自己估价。" + VIRAIL["zh"],
        "记价：写进回答的每个价格，写之前各记一条：query(kind='web_evidence', arguments=fares.record.arguments)，"
        "填好尖括号里的三项；几条可以同时发。记下的价 12 小时内有效。记价返回带 stay 的，写回答前照它把途中那一晚的房价也查了、记了。",
        "回答里每个价后面照抄记价返回的 cite（站点、查价时刻、链接）；没查到的价写“没查到”，不写估计值。"],
    en=["Look it up: flights with a connected fare tool (e.g. Kiwi.com's search-flight), trains and buses with Virail's "
        "search_transport when it is connected (OUIGO lines in France also with OUIGO's journey_search), stays with trivago, Booking.com "
        "and the like (a night the plan needs is priced too); a host "
        "that can open a browser (e.g. connected to Chrome) may open Skyscanner's or Booking's results page and read the "
        "price; with neither, give query(kind='links') prefilled links for the user to open. Never estimate a price. " + VIRAIL["en"],
        "Record it: each price you will quote, before you quote it, with query(kind='web_evidence', "
        "arguments=fares.record.arguments), its three angle-bracket values filled in; send several at once. A recorded "
        "fare is current for 12 hours. When a recording returns `stay`, price that night as it says before you answer.",
        "After each price in the answer, copy the `cite` its recording returned (site, time looked up, link); a price "
        "not found is said to be not found, not estimated."])

# One sentence for `next`, where a host reads first; it points to the block and adds nothing the block lacks.
POINTER = dict(zh="这一问涉及价格：写价格之前照 fares 查价，每个价先用 fares.record 记一条。",
               en="This message asks about prices: before quoting one, look it up and record it as fares says.")


def block(language: str, stay: dict | None = None) -> dict:
    """The `fares` block of a turn that answers a price question. `stay` (stays.block): the stored plan puts a night on
    the way; its step comes second, after looking up the fares, and its calls follow (2026-12-13)."""
    words = "en" if language == "en" else "zh"
    if stay:
        return dict(do=[STEPS[words][0], stay["say"], *STEPS[words][1:]], stay=stay, record=RECORD[words])
    return dict(do=STEPS[words], record=RECORD[words])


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
    url = evidence.get("url")
    if url:
        return f"（{site}，{stamp} 查，{url}）" if language != "en" else f"({site}, looked up {stamp}, {url})"
    if site:
        return f"（{site}，{stamp} 查）" if language != "en" else f"({site}, looked up {stamp})"
    return f"（{stamp} 查）" if language != "en" else f"(looked up {stamp})"
