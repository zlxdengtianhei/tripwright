"""A fictional traveler and plans in the same shape as a stored trip, so visitors see the real trip page; places with map links are real Vienna venues and coordinates."""
from __future__ import annotations

from typing import Any

SHOWN_DAY = 1  # the day the visitor home shows

_TITLE = ("维也纳三日", "Three days in Vienna")
_CITY = ("维也纳", "Vienna")
_PEOPLE = ("Lina", "Jonas")
# Real places in Vienna, so that their map links and basemap pins lead somewhere.
_PLACES = {
    "hbf": ("维也纳中央车站", "Vienna Central Station", "Wien Hauptbahnhof", [48.1851, 16.3765]),
    "square": ("圣斯蒂芬广场", "Stephansplatz", "Stephansplatz, Wien", [48.2085, 16.3731]),
    "market": ("纳旭市场", "Naschmarkt", "Naschmarkt, Wien", [48.1987, 16.3637]),
    "wrenkh": ("Wrenkh 素食餐馆", "Wrenkh", "Wrenkh, Bauernmarkt 10, Wien", [48.2089, 16.3709]),
    "boulderbar": ("Boulderbar 抱石馆", "Boulderbar Hauptbahnhof", "Boulderbar Hauptbahnhof, Wien", [48.1840, 16.3826]),
    "musikverein": ("维也纳金色大厅", "Musikverein", "Musikverein, Musikvereinsplatz 1, Wien", [48.2006, 16.3728]),
    "khm": ("维也纳艺术史博物馆", "Kunsthistorisches Museum", "Kunsthistorisches Museum, Wien", [48.2038, 16.3618]),
}
# (start, certainty, what, note, place)
_DAYS = [
    ("2027-02-10", ("到维也纳，在旧城走走", "Arrive, and a walk in the old town"), [
        ("a1", "13:10", "fixed", ("火车到站，先寄存行李", "Train arrives; leave the bags at the station"), ("已订票", "Ticket booked"), "hbf"),
        ("a2", "14:30", "estimated", ("从这里逛旧城，走到河边", "Walk through the old town to the river"), None, "square"),
        ("a3", "18:30", "estimated", ("晚饭，素食可点", "Dinner, with vegetarian dishes"), None, "wrenkh"),
    ]),
    ("2027-02-11", ("抱石，下午休息", "Bouldering, then a free afternoon"), [
        ("b1", "10:00", "estimated", ("抱石，现场租鞋", "Bouldering; rent shoes there"), ("你说过这里周四 9:00 开门", "You said it opens at 9:00 on Thursdays"), "boulderbar"),
        ("b2", "13:00", "estimated", ("回住处，下午不排", "Back to the room; nothing planned this afternoon"), None),
        ("b3", "19:30", "fixed", ("晚间音乐会", "Evening concert"), ("已订票，提前 20 分钟到", "Ticket booked; be there 20 minutes early"), "musikverein"),
    ]),
    ("2027-02-12", ("看一个展，坐车回家", "One exhibition, then home"), [
        ("c1", "10:30", "estimated", ("维也纳艺术史博物馆", "Kunsthistorisches Museum"), None, "khm"),
        ("c2", "12:45", "estimated", ("集市午饭，有素食摊", "Lunch at the market; it has a vegetarian stall"), None, "market"),
        ("c3", "15:40", "fixed", ("火车回程", "Train home"), ("已订票", "Ticket booked"), "hbf"),
    ]),
]
_WANTS = [
    ("w1", ("每天九点半以后再出门", "Never leave before 9:30"), ["b1", "c1"]),
    ("w2", ("Jonas 吃素，每顿都要有能点的", "Jonas is vegetarian; every meal needs something for him"), ["a3", "c2"]),
    ("w3", ("留一个下午休息", "Keep one afternoon free"), ["b2"]),
    ("w4", ("至少去一次抱石", "Go bouldering at least once"), ["b1"]),
]
_CHECKS = [(("维也纳艺术史博物馆周五几点开门", "When the Kunsthistorisches Museum opens on Friday"), "c1")]


def example_trip(lang: str) -> dict[str, Any]:
    pick = 0 if lang == "zh" else 1
    return {
        "title": _TITLE[pick],
        "version": 4,
        "plan": {
            "start": _DAYS[0][0],
            "end": _DAYS[-1][0],
            "areas": [_CITY[pick]],
            "places": [{"id": pid, "name": names[pick], "name_local": names[2], "coords": names[3]} for pid, names in _PLACES.items()],
            "people": [{"id": name.lower(), "name": name} for name in _PEOPLE],
            "days": [{
                "date": day,
                "title": title[pick],
                "plans": [{"tracks": [{"subject": [name.lower() for name in _PEOPLE], "blocks": [
                    {"id": bid, "start": start, "certainty": certainty, "text": text[pick], "note": note[pick] if note else None,
                     "place": place[0] if place else None}
                    for bid, start, certainty, text, note, *place in stops
                ]}]}],
            } for day, title, stops in _DAYS],
        },
        "items": [{"id": wid, "text": text[pick]} for wid, text, _ in _WANTS],
        "usages": [{"item_id": wid, "status": "used", "block_ids": blocks} for wid, _, blocks in _WANTS],
        "pending_checks": [{"question": question[pick], "block_id": block_id} for question, block_id in _CHECKS],
        "canvases": [],
    }
