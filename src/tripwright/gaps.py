"""What this message cannot be answered without and only the user knows: asked now, with options and a default.

Two gaps the service can tell from stored data and the clock, without a model:
- `stay:<date>`: the message asks for tomorrow's clock times (when to get up, leave, which departure) and nothing stored
  says where the user sleeps tonight, so no time counted back from the door can be right.
- `today:<date>`: the message says something must be confirmed, answered, paid or cancelled by a clock time within a day;
  whether to keep it is the user's decision, and it falls before the next good moment to ask.

Everything else waits: while one of these is open the setup questions (must-go places, real-time data, how to save) are not
asked in the same answer. Each is asked once; the next message settles it with its default (`consider.defaults`).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from tripwright.recall import dates_in
from tripwright.trip import aware

KINDS = ("stay:", "today:")  # how the IDs of these questions start
LODGING = re.compile(r"lodging|hotel|hostel|guest ?house|apartment|\bhut\b|\bstay\b|\broom\b|住宿|住处|酒店|旅馆|青旅|民宿|山屋|客栈", re.IGNORECASE)
STATION = re.compile(r"station|stop|transit|车站|火车站", re.IGNORECASE)
CLOCK_ASK = re.compile(r"几点|多早|起床|出门|出发|怎么走|哪班|哪趟|排到分钟|(?<![a-z])(?:what time|when (?:do|should)|get up|wake up|leave|set off|depart|how do (?:i|we) get|which (?:train|bus))(?![a-z])", re.IGNORECASE)
SAYS_STAY = re.compile(r"(?:我|我们|今晚|现在)[^，。；,.;\n]{0,4}住(?:在|的是)?(?!哪|宿|处|址|的地方|[一二两三四五几\d])[^\s，。；,.;]{2,}"
                       r"|(?<![a-z])(?:staying|sleeping|sleep|stay) (?:tonight )?(?:at|in|with)(?! (?:a|some) )\s+\w+", re.IGNORECASE)
STAY_KEY = re.compile(r"^(?:stay|lodging|hotel|hostel|base|accommodation)(?:$|[:_.-])|^(?:住处|住宿)", re.IGNORECASE)

_DAY = r"(?P<day>今晚|今天|今日|今夜|明早|明天上午|tonight|today|tomorrow morning)"
_CLOCK = r"(?P<hour>\d{1,2})(?:\s*[:：]\s*(?P<minute>\d{2})|\s*点\s*(?P<half>半)?|(?=\s*(?:am|pm)))\s*(?P<half_day>am|pm)?"
_ACT = r"确认|回复|答复|回话|付款|付清|交钱|取消|退掉|定下来|决定"
DUE = (re.compile(_DAY + r"[^。！？；\n]{0,8}?" + _CLOCK + r"\s*(?:之前|以前|前|截止)[^。！？；\n]{0,14}?(?:" + _ACT + ")", re.IGNORECASE),
       re.compile(r"(?:confirm|reply|answer|pay|cancel|decide)[^.!?\n]{0,40}?(?:by|before)\s+" + _CLOCK + r"\s*" + _DAY, re.IGNORECASE),
       re.compile(r"(?:confirm|reply|answer|pay|cancel|decide)[^.!?\n]{0,40}?(?:by|before)\s+" + _DAY + r"[ ,]*(?:at )?" + _CLOCK, re.IGNORECASE))

WORDS = dict(
    zh=dict(stay="明天（{day}）几点出门要从住处往回推，存档里没写今晚住哪。今晚住哪？① 就在{area}：我先按从{start}出发排（推荐）；"
                 "② 在别处：告诉我名字或地址，我按那里重排。不回就按①。",
            stay_default="今晚按住在{area}、从{start}出发算", centre="{area}市区",
            today="“{clause}”：{when} 到点，去留要你定。① 留：你去回对方确认，我按留着排（推荐）；② 不留：告诉我，那几天我改排。"
                  "不回就按①排；对方那边只能由你回。",
            today_default="“{clause}”按留着排"),
    en=dict(stay="Tomorrow's ({day}) leaving time counts back from where you sleep tonight, and nothing stored says where. Where is it? "
                 "1 In {area}: I plan from {start} for now (recommended). 2 Elsewhere: tell me the name or address and I redo it from "
                 "there. Without an answer I keep 1.",
            stay_default="Tonight counted as in {area}, leaving from {start}", centre="central {area}",
            today="“{clause}”: that falls due at {when}, and keeping it is your decision. 1 Keep it: you confirm with them and I plan with it "
                  "(recommended). 2 Drop it: tell me and I replan those days. Without an answer I plan with 1; only you can answer them.",
            today_default="“{clause}” planned as kept"))


def tonight(plan: dict, today: str) -> dict:
    return next((day for day in plan.get("days") or [] if day["date"] == today), {})


def stay_known(store, owner: str, plan: dict, today: str, text: str) -> bool:
    """Whether anything says where the user sleeps tonight: the message, today's base or a lodging block, a booked room
    from tonight or before, the trip's only lodging, or a ledger entry for it."""
    if SAYS_STAY.search(text):
        return True
    day = tonight(plan, today)
    rooms = {place["id"] for place in plan.get("places") or [] if LODGING.search(str(place.get("kind") or ""))}
    blocks = [block for option in day.get("plans") or [] for track in option.get("tracks") or [] for block in track.get("blocks") or []]
    if day.get("base") or len(rooms) == 1 or any({block.get("place"), block.get("destination")} & rooms for block in blocks):
        return True
    if any(LODGING.search(f"{booking.get('kind')} {booking.get('what')}") and booking.get("status") in ("bought", "booked", "contacted")
           and booking["date"] <= today for booking in plan.get("bookings") or []):
        return True
    for table in ("facts", "items"):
        for entry in store.all(table, owner):
            scope = entry.get("scope") or {}
            if entry.get("status", "active") == "active" and STAY_KEY.search(str(entry.get("key") or "")) \
                    and (scope.get("start") or today) <= today <= (scope.get("end") or today):
                return True
    return False


def _stay(store, owner: str, plan: dict | None, text: str, here: datetime, language: str) -> dict | None:
    if not plan or not CLOCK_ASK.search(text):
        return None
    today, tomorrow = f"{here:%Y-%m-%d}", f"{here + timedelta(days=1):%Y-%m-%d}"
    # The night before the trip is spent at home: only a night of the trip counts.
    if not plan["start"] <= today < plan["end"] or f"§day:{tomorrow[5:]}" not in dates_in(text, here, None) \
            or stay_known(store, owner, plan, today, text):
        return None
    w = WORDS[language]
    days = {day["date"]: day for day in plan.get("days") or []}
    area = (days.get(today) or days.get(tomorrow) or {}).get("area") or (plan.get("areas") or [""])[0]
    start = next((place["name"] for place in plan.get("places") or [] if place.get("area") == area and STATION.search(str(place.get("kind") or ""))),
                 w["centre"].format(area=area))
    return dict(id=f"stay:{today}", urgency="now", say=w["stay"].format(day=tomorrow, area=area, start=start),
                default=w["stay_default"].format(area=area, start=start), scope=dict(start=today, end=today),
                record=dict(facts=[dict(key=f"stay:{today}", value="<name or address>", text="<one sentence>", subject=["*"],
                                        true_from=here.isoformat(timespec="minutes"), invalidated_by="another lodging", source={"event": "this", "basis": "user_explicit"})]))


def _due(text: str, here: datetime, language: str) -> dict | None:
    for pattern in DUE:
        for match in pattern.finditer(text):
            hour, minute = int(match["hour"]), int(match.groupdict().get("minute") or (30 if match.groupdict().get("half") else 0))
            day, half_day = match["day"].lower(), (match["half_day"] or "").lower()
            evening = day in ("今晚", "今夜", "tonight") or re.search(r"晚上|夜里|下午", match.group(0))
            hour += 12 if hour < 12 and (half_day == "pm" or evening and not half_day) or hour == 12 and evening else 0
            if hour > 24 or minute > 59:
                continue
            when = here.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(
                days=1 if day in ("明早", "明天上午", "tomorrow morning") else 0, hours=hour, minutes=minute)
            if not here < when <= here + timedelta(hours=24):
                continue
            start = max((text.rfind(mark, 0, match.start()) for mark in "。！？；\n!?"), default=-1) + 1
            end = min((found for mark in "。！？；\n!?" if (found := text.find(mark, match.end())) >= 0), default=len(text))
            clause = text[start:end].strip(" ，,")
            if len(clause) > 60:
                clause = text[max(start, match.start() - 14):match.end()].strip(" ，,")
            w = WORDS[language]
            return dict(id=f"today:{when:%Y-%m-%dT%H:%M}", urgency="now", say=w["today"].format(clause=clause, when=f"{when:%m-%d %H:%M}"),
                        default=w["today_default"].format(clause=clause), scope={}, by=when.isoformat())
    return None


def asks(store, owner: str, plan: dict | None, text: str, *, at: str, language: str) -> list[dict]:
    """The open gaps of this user message, the one that falls due first; at most two."""
    from tripwright.consider import settled

    zone = (plan or {}).get("timezone")
    here = aware(at).astimezone(ZoneInfo(zone)) if zone else aware(at)
    language = "en" if language == "en" else "zh"
    done = {entry["id"] for entry in settled(store, owner)}
    found = [_due(text or "", here, language), _stay(store, owner, plan, text or "", here, language)]
    return [entry for entry in found if entry and entry["id"] not in done]
