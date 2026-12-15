"""A night on the way is priced too (2026-12-13).

In nine replays of a question where the user stays an extra day on the way home and never says "hotel", hosts priced
that night in one. The night is in the dates: one leg reaches a place, the next leaves it a day later. The service reads
it from the legs a host sends to `query(kind="links")`, the leg each recorded fare's claim names, and the stored plan's
travel blocks at `turn`, and answers with the night, a trivago call and stay links for it, and the recording call; a
fare answer repeats it until a room price for that night is recorded. Dates and places only, no model.

Offline; invented trips (Vienna, Paris, London, New York, 2027)."""
from __future__ import annotations

import asyncio
from datetime import date

import pytest

from test_a5_latest_and_evidence import make, query  # noqa: F401  (make is a fixture)
from test_links_and_fares import offline
from tripwright import fares, stays
from tripwright.query import fare_links

# Vienna to Paris by train on 10 April, a day in Paris, the flight home to London from Charles de Gaulle on 11 April
ON_THE_WAY = [("Vienna", "Paris", "2027-04-10"), ("CDG", "LHR", "2027-04-11")]


def test_a_leg_into_a_place_and_the_next_out_of_it_a_day_later_put_a_night_there():
    found = stays.nights(ON_THE_WAY)
    assert [(night["place"], night["checkin"], night["checkout"], night["nights"]) for night in found] == [
        ("Paris", "2027-04-10", "2027-04-11", 1)]
    assert found[0]["arrive"] == "Vienna → Paris 2027-04-10" and found[0]["leave"] == "CDG → LHR 2027-04-11"


def test_an_airport_and_its_city_are_one_place_and_legs_may_come_in_any_order():
    legs = [("Beauvais", "London", "2027-04-12"), ("Wien", "巴黎", "2027-04-10")]  # BVA is a Paris airport
    assert [(night["place"], night["checkout"], night["nights"]) for night in stays.nights(legs)] == [("Paris", "2027-04-12", 2)]


def test_a_change_of_airport_within_one_city_neither_arrives_nor_leaves():
    """Newark and JFK are both New York: the same-day ride between them does not take the night away."""
    legs = [("LHR", "EWR", "2027-05-01"), ("Newark", "JFK", "2027-05-01"), ("JFK", "MIA", "2027-05-02")]
    assert [(night["place"], night["checkin"], night["checkout"]) for night in stays.nights(legs)] == [
        ("New York City", "2027-05-01", "2027-05-02")]  # the night is named by the airport's city


def test_by_air_a_name_is_its_airport_and_by_ground_the_town_itself(monkeypatch):
    """Beauvais's airport is a Paris airport: flying from "Beauvais" is flying from Paris; a bus to a town of that name
    is a bus to that town. Here Beauvais is made a bus and train city for the test."""
    from tripwright.render import links

    monkeypatch.setattr(links, "ground_names", lambda: {"beauvais": "beauvais", "paris": "paris"})
    assert "code:PAR" in stays.keys("Beauvais", "air") and "code:PAR" not in stays.keys("Beauvais", "ground")
    assert "code:PAR" not in stays.keys("Beauvais")  # a bus and train city's name, mode unknown: the town
    # by bus from Paris to Beauvais, flying home from Beauvais the next day: the bus leaves Paris and a night is spent
    # in Beauvais; read as the airport, the bus would be a ride within Paris and that night would be lost
    legs = [("London", "Paris", "2027-06-01", "air"), ("Paris", "Beauvais", "2027-06-02", "ground"),
            ("Beauvais", "LHR", "2027-06-03", "air")]
    assert [(night["place"], night["checkin"]) for night in stays.nights(legs)] == [
        ("Paris", "2027-06-01"), ("Beauvais", "2027-06-02")]


def test_of_two_trains_on_two_days_only_the_earlier_one_puts_a_night_on_the_way():
    legs = [("Vienna", "Paris", "2027-04-10"), ("Vienna", "Paris", "2027-04-11"), ("CDG", "LHR", "2027-04-11")]
    assert [night["checkin"] for night in stays.nights(legs)] == ["2027-04-10"]


@pytest.mark.parametrize("legs", [
    [("Vienna", "Paris", "2027-04-10"), ("CDG", "LHR", "2027-04-10")],  # a connection on the same day
    [("LHR", "JFK", "2027-04-10"), ("JFK", "LHR", "2027-04-20")],  # ten nights: a trip's destination, not a stop
    [("LHR", "JFK", "2027-04-10")],  # nowhere onward
    [("Vienna", "Paris", "2027-04"), ("CDG", "LHR", "2027-04-11")],  # a month of prices has no night
])
def test_no_night_on_the_way(legs):
    assert stays.nights(legs) == []


def test_a_night_back_home_is_not_a_night_away():
    """Home is where the earliest leg leaves from: London, between Paris and New York."""
    legs = [("London", "Paris", "2027-04-10"), ("Paris", "London", "2027-04-11"), ("LHR", "JFK", "2027-04-12")]
    assert [night["place"] for night in stays.nights(legs)] == ["Paris"]


def test_a_night_the_plan_already_places_is_left_out():
    assert stays.nights(ON_THE_WAY, booked={"2027-04-10"}) == []


def test_links_with_a_night_on_the_way_answer_with_the_stay_right_after_kind(make):
    service = make(None, router=offline)
    result = query(service, "links", legs=[{"from": "Vienna", "to": "Paris", "date": "2027-04-10", "by": "train"},
                                           {"from": "CDG", "to": "LHR", "date": "2027-04-11"}], adults=2, currency="EUR")
    assert list(result)[:3] == ["status", "kind", "stay"]
    stay = result["stay"]
    # a step to do before answering, not one to offer (2026-12-13: told "if the plan sleeps there, price it too", hosts
    # wrote "I can look up a hotel if you like"), with the total and the room search ready to send
    assert stay["say"].startswith("写回答前先查途中这一晚的房价，不要改成问用户要不要查：Paris 2027-04-10 入住、2027-04-11 退房")
    assert "总价要把这一晚算进去" in stay["say"] and "参数已填好" in stay["say"] and "凌晨" in stay["say"]
    night = stay["nights"][0]
    assert night["trivago"] == dict(tool="trivago-accommodation-radius-search", arguments=dict(
        latitude=48.853, longitude=2.349, arrival="2027-04-10", departure="2027-04-11", adults=2, rooms=1))
    assert [row["site"] for row in night["links"]] == ["booking", "airbnb", "hostelworld", "vio"]
    assert "checkin=2027-04-10&checkout=2027-04-11&group_adults=2" in night["links"][0]["url"]
    assert night["claim"] == "<哪家>，Paris，2027-04-10 入住、2027-04-11 退房，2 人，<每晚价还是总价>"
    assert stay["record"] == fares.RECORD["zh"]
    # the night's claim filled in is a recording the service takes
    arguments = dict(stay["record"]["arguments"], url="https://www.trivago.com/en-US/example-hotel",
                     quote="Hotel Example: 120 EUR per night", claim=night["claim"].replace("<哪家>", "Hotel Example")
                     .replace("<每晚价还是总价>", "每晚价"))
    recorded = asyncio.run(service.query("alice", "web_evidence", arguments))
    assert recorded["evidence"]["type"] == "fare" and recorded["cite"].startswith("（trivago.com，")


def test_links_in_english_and_links_without_a_night_on_the_way(make):
    service = make(None, router=offline)
    english = fare_links(dict(legs=[{"from": "Vienna", "to": "Paris", "date": "2027-04-10", "by": "ground"},
                                    {"from": "CDG", "to": "LHR", "date": "2027-04-11"}]), "en")
    assert english["stay"]["say"].startswith(
        "Before you answer, price the night on the way; do not offer to look it up later: Paris, 2027-04-10 to 2027-04-11")
    assert "The total includes this night." in english["stay"]["say"]
    assert english["stay"]["nights"][0]["claim"].endswith("1 adult, <per night or for the stay>")
    plain = query(service, "links", legs=[{"from": "LHR", "to": "JFK", "date": "2027-02-10"},
                                          {"from": "JFK", "to": "LHR", "date": "2027-02-17"}])
    assert "stay" not in plain


def plan_on_the_way(base: str | None = None) -> dict:
    """An invented stored plan: the train from Vienna to Paris on 10 April, the flight home from Paris on 11 April."""
    def day(date, block):
        return dict(date=date, title=date, area="europe", **({"base": base} if base and date == "2027-04-10" else {}),
                    plans=[dict(name="main", tracks=[dict(subject=["p1"], blocks=[block])])])
    places = [dict(id=key, name=name, name_local=name, area="europe") for key, name in
              (("vienna", "Vienna"), ("paris", "Paris"), ("cdg", "CDG"), ("london", "London"), ("hotel", "Hotel Example"))]
    return dict(id="trip-on-the-way", title="Vienna to London by Paris", start="2027-04-10", end="2027-04-11",
                timezone="Europe/Paris", areas=["europe"], people=[dict(id="p1", name="Traveller")], places=places, days=[
                    day("2027-04-10", dict(id="b-train", start="09:00", end="20:00", kind="travel", mode="rail",
                                           origin="vienna", destination="paris", text="Vienna → Paris")),
                    day("2027-04-11", dict(id="b-flight", start="19:00", end="19:30", kind="travel", mode="air",
                                           origin="cdg", destination="london", text="CDG → London"))])


def test_a_price_question_on_a_stored_plan_with_a_night_on_the_way_gets_its_step_second(make):
    block = make(plan_on_the_way()).turn("alice", "火车票和回伦敦的机票各多少钱？")["fares"]
    assert block["do"][0] == fares.STEPS["zh"][0] and block["do"][2:] == fares.STEPS["zh"][1:]
    assert "Paris 2027-04-10 入住、2027-04-11 退房" in block["do"][1] and block["do"][1] == block["stay"]["say"]
    assert block["stay"]["nights"][0]["trivago"]["arguments"]["arrival"] == "2027-04-10"
    assert block["record"] == fares.RECORD["zh"]


def test_a_stored_plan_that_already_places_the_night_gets_the_plain_block(make):
    assert make(plan_on_the_way(base="hotel")).turn("alice", "火车票和回伦敦的机票各多少钱？")["fares"] == fares.block("zh")


def test_the_plans_legs_are_its_travel_blocks_by_name_and_a_stay_booking_places_a_night():
    plan = dict(plan_on_the_way(), bookings=[dict(id="bk", date="2027-04-10", kind="hotel", what="Hotel Example",
                                                  subject=["p1"], status="booked")])
    legs, booked = stays.plan_legs(plan)
    assert legs == [("Vienna", "Paris", "2027-04-10", "rail"), ("CDG", "London", "2027-04-11", "air")]
    assert booked == {"2027-04-10"}
    assert stays.plan_legs(None) == ([], set())


# --- the night from recorded fares (2026-12-13, second round) ---------------------------------------------------------
# In 24 replayed overnight questions every host recorded its flight fares and sent only the ground leg to links, so the
# night showed in neither alone; a recorded fare's claim names its leg, and the session's legs together show it.

TODAY = date(2027, 3, 1)


@pytest.mark.parametrize("claim, leg", [
    ("VIE→CDG 2027-04-10 06:15 OS411, 1 adult one-way, personal item only", ("VIE", "CDG", "2027-04-10", "air")),
    ("Austrian OS411 VIE→CDG, 14 Jun 2027, dep 19:50 arr 22:10", ("VIE", "CDG", "2027-06-14", "air")),
    ("LHR→KEF(FI)→JFK(FI) 13 Apr 21:50 → 14 Apr 11:00, 1 adult", ("LHR", "JFK", "2027-04-13", "air")),
    ("CDG→LGW / STN→VIE 8 Jun 2027 18:40 dep, arrives 9 Jun", ("CDG", "VIE", "2027-06-08", "air")),
    ("JFK→LHR 04/22 22:10→04/23 10:55, 1 adult", ("JFK", "LHR", "2027-04-22", "air")),
    ("JFK→LHR 2027年4月22日 22:10", ("JFK", "LHR", "2027-04-22", "air")),
    ("One-way London Heathrow to Paris, 14 Jun 2027, 1 adult", ("One-way London Heathrow", "Paris", "2027-06-14", None)),
    # a round trip: the way out only, not the return's codes on the way out's date
    ("London LHR→Vienna VIE 14 Apr 2027 via FRA, return VIE→LHR 22 Apr, 1 adult", ("London LHR", "Vienna VIE", "2027-04-14", None)),
    ("LHR→VIE 14 Apr 2027 + VIE→LHR 22 Apr, 1 adult", ("LHR", "VIE", "2027-04-14", "air")),
])
def test_a_fare_claim_names_its_leg_first_code_to_last_on_the_first_date(claim, leg):
    assert stays.claim_leg(claim, TODAY) == leg


@pytest.mark.parametrize("claim", [
    "Hotel Example, Paris, 10–11 Apr, 1 adult, per night",  # a room names no route
    "VIE→CDG, 1 adult",  # no date
    "VIE→CDG 05/04, 1 adult",  # May or April: not read
    "Climbing shoes at an example shop",
])
def test_a_claim_without_a_route_and_a_date_names_no_leg(claim):
    assert stays.claim_leg(claim, TODAY) is None


def test_a_station_is_the_town_it_names_and_a_night_by_air_is_named_by_the_airports_city():
    assert [stays.resolved(name) for name in ("Paris Gare de Lyon", "Wien Hbf", "One-way London Heathrow")] == [
        "PAR", "VIE", "LHR"]
    assert stays.shown("BVA", "air") == "Paris" and stays.shown("Wien Hbf", "ground") == "Vienna"


def fare(service, claim, quote="120 EUR"):
    arguments = dict(fares.RECORD["en"]["arguments"], url=f"https://www.kiwi.com/u/{abs(hash(claim)) % 10 ** 8}",
                     quote=quote, claim=claim)
    return asyncio.run(service.query("alice", "web_evidence", arguments))


def test_a_ground_leg_sent_to_links_and_a_flight_fare_recorded_the_next_day_put_the_night_in_the_record(make, monkeypatch):
    """Vienna to Paris by train on 9 April (links), the flight from Paris to Madrid on 10 April (a recorded fare):
    the fare's answer tells the night in Paris, after `say`, until a room price for it is recorded."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    plain = query(service, "links", legs=[{"from": "Wien", "to": "Paris", "date": "2027-04-09", "by": "train"}])
    assert "stay" not in plain
    first = fare(service, "CDG→MAD 2027-04-10 07:30 IB3401, 1 adult")
    assert list(first)[:5] == ["status", "kind", "cite", "say", "stay"]
    assert [(night["place"], night["checkin"], night["checkout"]) for night in first["stay"]["nights"]] == [
        ("Paris", "2027-04-09", "2027-04-10")]
    assert first["stay"]["nights"][0]["trivago"]["arguments"]["arrival"] == "2027-04-09"
    assert first["say"].endswith("写回答前还有一步：照 stay 查途中那一晚（Paris 2027-04-09）的房价、记价，总价算进去。")
    # every fare answer repeats it until that night's room price is recorded
    again = fare(service, "CDG→MAD 2027-04-10 10:45 AF1300, 1 adult", quote="140 EUR")
    assert [night["checkin"] for night in again["stay"]["nights"]] == ["2027-04-09"]
    room = fare(service, "Hotel Example, Paris, 2027-04-09 入住、2027-04-10 退房，1 人，每晚价", quote="Hotel Example: 98 EUR")
    assert "stay" not in room and "stay" not in fare(service, "CDG→MAD 2027-04-10 13:05 UX1028, 1 adult", quote="150 EUR")
    # links asked again with a leg of that night answers with it: its stay links are what the call is for; links for
    # another part of the trip does not repeat it
    assert "stay" in query(service, "links", legs=[{"from": "Wien", "to": "Paris", "date": "2027-04-09", "by": "train"}])
    assert "stay" not in query(service, "links", legs=[{"from": "MAD", "to": "VIE", "date": "2027-04-20"}])


def test_fares_recorded_first_and_the_ground_leg_sent_after_put_the_night_in_the_links_answer(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    assert "stay" not in fare(service, "VIE→CDG 2027-04-09 18:00 OS417, 1 adult")
    assert "stay" not in fare(service, "LYS→MAD 2027-04-11 07:30 IB3401, 1 adult")  # nothing joins Paris to Lyon yet
    answer = query(service, "links", legs=[{"from": "Paris", "to": "Lyon", "date": "2027-04-10", "by": "train"}])
    nights = [(night["place"], night["checkin"]) for night in answer["stay"]["nights"]]
    assert nights == [("Paris", "2027-04-09"), ("Lyon", "2027-04-10")]


def test_an_unlinked_ground_leg_still_counts_its_legs_and_returns_stay(make, monkeypatch):
    """A ground city the service has no ID for goes to `unlinked` without failing, and still joins session legs."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    res = query(service, "links", legs=[{"from": "Innsbruck Hbf", "to": "Mittenwald", "date": "2027-06-15",
                                         "by": "train"}])
    assert res["status"] == "links" and res["links"] == []
    assert res["unlinked"][0]["missing"] == ["Mittenwald"]
    told = fare(service, "LHR→INN, 14 Jun 2027, dep 17:50 arr 21:30, 1 adult")
    assert [(night["place"], night["checkin"]) for night in told["stay"]["nights"]] == [("Innsbruck", "2027-06-14")]


def test_a_flight_fare_alone_and_a_round_trip_tell_no_night(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    assert "stay" not in fare(service, "LHR→JFK 2027-04-10 10:00, 1 adult")
    assert "stay" not in fare(service, "JFK→LHR 2027-04-20 18:00, 1 adult")
    assert "stay" not in query(service, "links", legs=[{"from": "LHR", "to": "JFK", "date": "2027-04-10"},
                                                       {"from": "JFK", "to": "LHR", "date": "2027-04-20"}])


def test_a_room_search_for_a_place_the_table_does_not_know_leaves_its_coordinates_to_the_host():
    night = dict(place="Example Village", checkin="2027-04-10", checkout="2027-04-11")
    assert stays.trivago(night)["arguments"]["latitude"] == "<Example Village 市中心的纬度>"
    assert stays.trivago(night, language="en")["arguments"]["longitude"] == "<longitude of central Example Village>"
    # a night reached by an airport named alone is searched around its city
    assert stays.point("BVA") == stays.point("Paris") == (48.853, 2.349)


@pytest.mark.parametrize("claim, day", [
    ("Hotel Example, Paris, check-in 2027-04-09, check-out 2027-04-10, 1 adult, per night", "2027-04-09"),
    ("示例酒店，维也纳，2027年4月9日入住，每晚价", "2027-04-09"),
    ("CDG→MAD 2027-04-10 07:30 IB3401, 1 adult", None),  # a flight
    ("Railjet Wien–Paris 9 Apr 2027, 1 adult", None),  # a train names no room
])
def test_a_room_fare_is_a_claim_with_a_room_a_date_and_no_route(claim, day):
    assert stays.room_day(claim, TODAY) == day


# --- after the review of the night on the way (2026-12-13, fourth round) ----------------------------------------------

def night(place, checkin, checkout, **more):
    return dict(place=place, checkin=checkin, checkout=checkout, nights=1, arrive=f"X → {place} {checkin}",
                leave=f"{place} → Y {checkout}", **more)


def test_the_step_says_the_room_search_is_filled_in_only_when_it_is():
    unknown = [night("Example Village", "2027-04-10", "2027-04-11")]
    assert "参数已填好" not in stays.say(unknown) and "尖括号里的经纬度先填上那座城中心的" in stays.say(unknown)
    assert "angle brackets" in stays.say(unknown, "en") and "filled in" not in stays.say(unknown, "en")
    assert "参数已填好" in stays.say([night("Paris", "2027-04-10", "2027-04-11")])


def test_one_city_reached_at_two_airports_is_one_night():
    found = stays.nights([("VIE", "CDG", "2027-04-09", "air"), ("VIE", "ORY", "2027-04-09", "air"),
                          ("Vienna", "Paris", "2027-04-09", "train"), ("CDG", "MAD", "2027-04-10", "air")])
    assert [(each["place"], each["checkin"]) for each in found] == [("Paris", "2027-04-09")]


def test_the_city_coordinates_name_their_source_and_licence():
    from tripwright.render import links

    head = (links.files(links.__package__) / "city_coords.tsv").read_text(encoding="utf-8").splitlines()[:5]
    assert any("OpenTravelData" in line for line in head) and any("CC BY 4.0" in line for line in head)
    assert any("scripts/build_city_coords.py" in line for line in head) and any("Read 2026-12-12" in line for line in head)


# --- structured `date` and `place` on room & leg fares (D-43) ---------------------------------------------------------

def fare_with(service, claim, quote="120 EUR", **extra):
    url = f"https://www.trivago.com/en-US/{abs(hash((claim, quote, tuple(sorted(extra.items()))))) % 10 ** 8}"
    arguments = dict(fares.RECORD["en"]["arguments"], url=url, quote=quote, claim=claim, **extra)
    return asyncio.run(service.query("alice", "web_evidence", arguments))


def test_two_cities_same_night_with_place_and_date_clears_only_that_city_and_avoids_substring_bugs(make, monkeypatch):
    """pr28-review Probe 1: Munich+Rome ('from' contains 'rom') and New York+Los Angeles ('Plaza' contains 'la').
    Without `place`+`date`, main clears the whole date; with `place`+`date`, only the declared city clears."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")

    # 1. Munich + Rome on 2027-04-09, claim contains "from trivago":
    #    With `place="Munich"` + `date="2027-04-09"`, Munich clears and Rome stays in `stay`.
    service = make(None, router=offline)
    query(service, "links", legs=[
        {"from": "VIE", "to": "MUC", "date": "2027-04-09"},
        {"from": "MUC", "to": "LIS", "date": "2027-04-10"},
        {"from": "VIE", "to": "FCO", "date": "2027-04-09"},
        {"from": "FCO", "to": "LIS", "date": "2027-04-10"},
    ])
    after_munich = fare_with(
        service, "Hotel Example, Munich, check-in 2027-04-09, from trivago, per night",
        quote="Hotel Example: 130 EUR", date="2027-04-09", place="Munich",
    )
    assert [n["place"] for n in after_munich["stay"]["nights"]] == ["Rome"]
    # Recording Rome by IATA city code ("ROM") clears the remaining Rome night.
    after_rome = fare_with(
        service, "Hotel Colosseo, Rome, check-in 2027-04-09, per night",
        quote="Hotel Colosseo: 145 EUR", date="2027-04-09", place="ROM",
    )
    assert "stay" not in after_rome

    # 2. Same Munich + Rome setup WITHOUT `place`+`date`: matches main fallback (clears both on that day).
    service_main = make(None, router=offline)
    query(service_main, "links", legs=[
        {"from": "VIE", "to": "MUC", "date": "2027-04-09"},
        {"from": "MUC", "to": "LIS", "date": "2027-04-10"},
        {"from": "VIE", "to": "FCO", "date": "2027-04-09"},
        {"from": "FCO", "to": "LIS", "date": "2027-04-10"},
    ])
    plain = fare_with(
        service_main, "Hotel Example, Munich, check-in 2027-04-09, from trivago, per night",
        quote="Hotel Example: 130 EUR",
    )
    assert "stay" not in plain

    # 3. New York City + Los Angeles on 2027-04-09, claim contains "Plaza":
    #    With `place="NYC"` + `date="2027-04-09"`, NYC clears and Los Angeles stays in `stay`.
    service_us = make(None, router=offline)
    query(service_us, "links", legs=[
        {"from": "LHR", "to": "JFK", "date": "2027-04-09"},
        {"from": "JFK", "to": "MIA", "date": "2027-04-10"},
        {"from": "LHR", "to": "LAX", "date": "2027-04-09"},
        {"from": "LAX", "to": "MIA", "date": "2027-04-10"},
    ])
    after_nyc = fare_with(
        service_us, "Hotel Plaza, New York, check-in 2027-04-09, per night",
        quote="Hotel Plaza: 210 USD", date="2027-04-09", place="NYC",
    )
    assert [n["place"] for n in after_nyc["stay"]["nights"]] == ["Los Angeles"]
    after_lax = fare_with(
        service_us, "Sunset Stay 190 USD",  # no room keyword or date in claim; structured fields suffice
        quote="Sunset Stay: 190 USD", date="2027-04-09", place="Los Angeles",
    )
    assert "stay" not in after_lax


def test_structured_place_handles_codes_chinese_accents_ground_cities_and_single_other_city(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")

    # 1. Munich + Zürich: Chinese name clears Munich, accent-free "Zurich" clears Zürich.
    service = make(None, router=offline)
    query(service, "links", legs=[
        {"from": "VIE", "to": "MUC", "date": "2027-04-09"},
        {"from": "MUC", "to": "LIS", "date": "2027-04-10"},
        {"from": "VIE", "to": "ZRH", "date": "2027-04-09"},
        {"from": "ZRH", "to": "LIS", "date": "2027-04-10"},
    ])
    r1 = fare_with(service, "慕尼黑示例酒店 120 EUR", quote="120 EUR", date="2027-04-09", place="慕尼黑")
    assert [n["place"] for n in r1["stay"]["nights"]] == ["Zürich"]
    r2 = fare_with(service, "Zurich Stay 180 CHF", quote="180 CHF", date="2027-04-09", place="Zurich")
    assert "stay" not in r2

    # 2. Single night in Rome: recording a room fare in Munich does NOT clear Rome.
    service_one = make(None, router=offline)
    query(service_one, "links", legs=[
        {"from": "VIE", "to": "FCO", "date": "2027-04-09"},
        {"from": "FCO", "to": "LIS", "date": "2027-04-10"},
    ])
    wrong_city = fare_with(service_one, "Hotel Munich 120 EUR", quote="120 EUR", date="2027-04-09", place="MUC")
    assert [n["place"] for n in wrong_city["stay"]["nights"]] == ["Rome"]

    # 3. Ground-only city Basel + Zürich on same night: "Bâle" clears only Basel.
    service_grd = make(None, router=offline)
    query(service_grd, "links", legs=[
        {"from": "Paris", "to": "Basel", "date": "2027-04-09", "by": "train"},
        {"from": "Basel", "to": "Munich", "date": "2027-04-10", "by": "train"},
        {"from": "Paris", "to": "Zürich", "date": "2027-04-09", "by": "train"},
        {"from": "Zürich", "to": "Munich", "date": "2027-04-10", "by": "train"},
    ])
    after_basel = fare_with(service_grd, "Basel Hotel 140 CHF", quote="140 CHF", date="2027-04-09", place="Bâle")
    assert [n["place"] for n in after_basel["stay"]["nights"]] == ["Zürich"]

    # 4. Ambiguous city code disambiguation: Florence IT (FLR) vs Florence US (FLO), and 3-letter city Kos (KGS) vs KOS.
    n_flr = stays.nights([("VIE", "FLR", "2027-04-09", "air"), ("FLR", "MAD", "2027-04-10", "air")])[0]
    n_flo = stays.nights([("ATL", "FLO", "2027-04-09", "air"), ("FLO", "CLT", "2027-04-10", "air")])[0]
    assert [n["arrive"] for n in stays.unpriced([n_flr, n_flo], [("2027-04-09", "Florence, IT")])] == [n_flo["arrive"]]
    assert stays.same_place(n_flr, "FLR") and not stays.same_place(n_flo, "FLR")
    n_kos = stays.nights([("ATH", "KGS", "2027-04-09", "air"), ("KGS", "VIE", "2027-04-10", "air")])[0]
    assert stays.same_place(n_kos, "Kos") and stays.same_place(n_kos, "KGS") and not stays.same_place(n_kos, "KOS")


def test_structured_date_on_flight_fare_and_same_url_dedup_distinguishes_date_and_place(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    query(service, "links", legs=[{"from": "Wien", "to": "Paris", "date": "2027-04-09", "by": "train"}])
    # Flight fare has no date in claim text (or dot date), only structured `date="2027-04-10"`: still triggers Paris night.
    flight = fare_with(service, "CDG→MAD 07:30 IB3401, 1 adult", quote="89 EUR", date="2027-04-10")
    assert [(n["place"], n["checkin"]) for n in flight["stay"]["nights"]] == [("Paris", "2027-04-09")]

    # Same URL & quote with different `date` or `place` are NOT collapsed as duplicates; equivalent city code deduplicates.
    same_url = dict(fares.RECORD["en"]["arguments"], url="https://www.trivago.com/en-US/same-page", quote="120 EUR")
    r_d1 = asyncio.run(service.query("alice", "web_evidence", dict(same_url, claim="Hotel A Paris", date="2027-04-09", place="Paris")))
    assert "reused" not in r_d1 and "stay" not in r_d1  # cleared Paris 2027-04-09
    r_d1_code = asyncio.run(service.query("alice", "web_evidence", dict(same_url, claim="Hotel A Paris", date="2027-04-09", place="PAR")))
    assert r_d1_code["reused"] is True and r_d1_code["evidence"]["id"] == r_d1["evidence"]["id"]
    r_d2 = asyncio.run(service.query("alice", "web_evidence", dict(same_url, claim="Hotel A Paris next night", date="2027-04-10", place="Paris")))
    assert "reused" not in r_d2 and r_d2["evidence"]["id"] != r_d1["evidence"]["id"]
    r_other_city = asyncio.run(service.query("alice", "web_evidence", dict(same_url, claim="Hotel A Rome", date="2027-04-09", place="Rome")))
    assert "reused" not in r_other_city and r_other_city["evidence"]["id"] != r_d1["evidence"]["id"]


def test_fare_place_probe2_lowercase_iata_codes_match_links_code_and_keep_three_letter_city_names(make, monkeypatch):
    """pr33-review Probe 2: lowercase 3-letter IATA codes must match links.code across the entire table (fixing all 61
    collisions such as bud/waw/krk/las/sea/rio/sao), while preserving 3-letter city names like Kos->KGS and Pau->PUF."""
    from tripwright.render import links

    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")

    for code in ("bud", "waw", "krk", "las", "sea", "rio", "sao", "kos"):
        assert links.fare_place(code) == links.code(code) == code.upper()
    # Preserve title-case 3-letter city names and non-IATA 3-letter city names.
    assert links.fare_place("Kos") == "KGS"
    assert links.fare_place("Pau") == "PUF"
    assert links.fare_place("pau") == "PUF"
    assert links.fare_place("Bud") == "BUD"

    # Full-table invariant: every 3-letter IATA code in flight_places.tsv resolves identically in lower and upper case.
    all_codes = sorted({code for _, code in links.flight_places()["places"] if len(code) == 3 and code.isalpha()})
    mismatches = [c for c in all_codes if links.fare_place(c.lower()) != links.code(c.lower()) or links.fare_place(c) != c]
    assert mismatches == []

    # End-to-end: VIE -> BUD -> LIS with place="bud" clears Budapest's overnight reminder.
    service = make(None, router=offline)
    query(service, "links", legs=[
        {"from": "VIE", "to": "BUD", "date": "2027-04-09"},
        {"from": "BUD", "to": "LIS", "date": "2027-04-10"},
    ])
    res = fare_with(service, "Hotel Danube 2027-04-09", quote="110 EUR", date="2027-04-09", place="bud")
    assert "stay" not in res


def test_air_leg_country_qualified_florence_us_and_basel_country_refusal(make, monkeypatch):
    """pr33-review2 Probe 3 & Basel qualifier regression:
    - An air-leg night in 'Florence, US' (FLO) must NOT be equated to Italian 'FLR': 'Florence, US' and 'FLO' clear the
      night while 'Florence, IT' and 'FLR' leave it open.
    - Country-qualified 'Basel, US' (and other qualified Basel strings) must NOT be accepted as Swiss Basel; plain
      'Basel' still clears only the Basel ground night."""
    from tripwright.render import links

    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")

    n_flo_air = stays.nights([
        ("CLT", "Florence, US", "2027-04-09", "air"),
        ("Florence, US", "ATL", "2027-04-10", "air"),
    ])[0]
    for good in ("Florence, US", "FLO", "flo"):
        assert stays.same_place(n_flo_air, good), good
    for wrong in ("Florence, IT", "FLR", "flr"):
        assert not stays.same_place(n_flo_air, wrong), wrong

    # End-to-end: Florence, US / FLO clear the US overnight; Florence, IT / FLR keep it open.
    for clearing in ("Florence, US", "FLO"):
        svc = make(None, router=offline)
        query(svc, "links", legs=[
            {"from": "CLT", "to": "Florence, US", "date": "2027-04-09"},
            {"from": "Florence, US", "to": "ATL", "date": "2027-04-10"},
        ])
        res = fare_with(svc, "Florence SC Motel 95 USD", quote="95 USD", date="2027-04-09", place=clearing)
        assert "stay" not in res, clearing

    for wrong in ("Florence, IT", "FLR"):
        svc = make(None, router=offline)
        query(svc, "links", legs=[
            {"from": "CLT", "to": "Florence, US", "date": "2027-04-09"},
            {"from": "Florence, US", "to": "ATL", "date": "2027-04-10"},
        ])
        res = fare_with(svc, "Hotel Arno 150 EUR", quote="150 EUR", date="2027-04-09", place=wrong)
        assert [n["place"] for n in res["stay"]["nights"]] == ["Florence"], wrong

    # Country-qualified Basel (including Basel, US / Basel, JP / Basel, CH) must be refused with both paths,
    # while plain Basel still clears only the Swiss Basel ground night.
    for qualified in ("Basel, US", "Basel, JP", "Basel (US)", "Basel, CH", "Basel (CH)"):
        with pytest.raises(ValueError, match=r"no city or airport.*omit place"):
            links.fare_place(qualified)

    service_ch = make(None, router=offline)
    query(service_ch, "links", legs=[
        {"from": "Paris", "to": "Basel", "date": "2027-04-09", "by": "train"},
        {"from": "Basel", "to": "Munich", "date": "2027-04-10", "by": "train"},
        {"from": "Paris", "to": "Zürich", "date": "2027-04-09", "by": "train"},
        {"from": "Zürich", "to": "Munich", "date": "2027-04-10", "by": "train"},
    ])
    with pytest.raises(ValueError, match=r"no city or airport.*omit place"):
        fare_with(service_ch, "US Basel Inn 110 USD", quote="110 USD", date="2027-04-09", place="Basel, US")
    after_basel = fare_with(service_ch, "Basel Hotel 140 CHF", quote="140 CHF", date="2027-04-09", place="Basel")
    assert [n["place"] for n in after_basel["stay"]["nights"]] == ["Zürich"]


# --- structured `from` and `to` on flight/train/bus fares (D-45 ② / D-46 ①) -----------------------------------------

NIGHT_TRAIN_HAMBURG_CLAIMS = [
    "HAM-AMS-DUB KLM KL1758/KL1145, 27.08.2027 18:40-22:25, 1 Erwachsener, nur Personal Item",
    "Hamburg–Dublin one-way, 27 Aug 2027, 1 adult, evening departure, cheapest same-evening arrival",
    "Hamburg–Dublin one-way, 27.8.2027, KLM KL1758/KL1145 via AMS, 18:40→22:25, 1 adult, personal item only",
    "HAM–AMS–DUB KLM KL1758/KL1145, 27.08.2027 18:40→22:25, 1 adult, personal item only",
    "HAM-AMS-DUB KLM KL1758/KL1145, 27.08.2027 18:40 -> 22:25, 1 adult, personal item only",
]

NIGHT_TRAIN_BERLIN_CLAIMS = [
    "Finnair AY1436 BER 18:05 → HEL 21:00, 18 Jun 2027, 1 adult, personal item only",
    "Finnair AY1438 BER-HEL 18 Jun 2027 20:05-23:00, 1 adult, economy, personal item only, one-way",
    "Berlin–Helsinki one-way, Finnair AY1438, 18 June 2027, 1 adult, personal item only",
    "Eurowings EW8230 BER-HEL 18 Jun 2027 16:00-19:00, 1 adult, personal item only",
]


def test_night_train_plus_next_day_flight_claims_need_from_to_date_and_match_main_without_them(make, monkeypatch):
    """Exact host-shaped claims from milan-route analysis: without `from`/`to`, `claim_leg` returns None and `stay`
    does not fire (same as main); with `from`+`to`+`date`, the night in the arrival city is computed cleanly."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")

    # 1. Basel SBB -> Hamburg Hbf night train on 2027-08-26 + next-day flight HAM -> DUB on 2027-08-27.
    for index, claim_text in enumerate(NIGHT_TRAIN_HAMBURG_CLAIMS):
        assert stays.claim_leg(claim_text, TODAY) is None
        assert stays.claim_leg(claim_text, TODAY, date="2027-08-27") is None

        svc_plain = make(None, router=offline)
        query(svc_plain, "links", legs=[{"from": "Basel SBB", "to": "Hamburg Hbf", "date": "2027-08-26", "by": "train"}])
        res_plain = fare_with(svc_plain, claim_text, quote="165 EUR", date="2027-08-27")
        assert "stay" not in res_plain
        assert "from" not in res_plain["evidence"] and "to" not in res_plain["evidence"]

        origin_arg, dest_arg = ("HAM", "DUB") if index % 2 == 0 else ("Hamburg", "Dublin")
        svc_struct = make(None, router=offline)
        query(svc_struct, "links", legs=[{"from": "Basel SBB", "to": "Hamburg Hbf", "date": "2027-08-26", "by": "train"}])
        res_struct = fare_with(
            svc_struct, claim_text, quote="165 EUR",
            **{"date": "2027-08-27", "from": origin_arg, "to": dest_arg},
        )
        assert [(n["place"], n["checkin"], n["checkout"]) for n in res_struct["stay"]["nights"]] == [
            ("Hamburg", "2027-08-26", "2027-08-27"),
        ]
        assert res_struct["evidence"]["from"] == origin_arg and res_struct["evidence"]["to"] == dest_arg
        assert res_struct["evidence"]["date"] == "2027-08-27"

    # 2. Brussels -> Berlin night train on 2027-06-17 + next-day flight BER -> HEL on 2027-06-18.
    for index, claim_text in enumerate(NIGHT_TRAIN_BERLIN_CLAIMS):
        assert stays.claim_leg(claim_text, TODAY) is None
        assert stays.claim_leg(claim_text, TODAY, date="2027-06-18") is None

        svc_plain = make(None, router=offline)
        query(svc_plain, "links", legs=[{"from": "Brussels", "to": "Berlin", "date": "2027-06-17", "by": "train"}])
        assert "stay" not in fare_with(svc_plain, claim_text, quote="120 EUR", date="2027-06-18")

        origin_arg, dest_arg = ("BER", "HEL") if index % 2 == 0 else ("Berlin", "Helsinki")
        svc_struct = make(None, router=offline)
        query(svc_struct, "links", legs=[{"from": "Brussels", "to": "Berlin", "date": "2027-06-17", "by": "train"}])
        res_struct = fare_with(
            svc_struct, claim_text, quote="120 EUR",
            **{"date": "2027-06-18", "from": origin_arg, "to": dest_arg},
        )
        assert [(n["place"], n["checkin"], n["checkout"]) for n in res_struct["stay"]["nights"]] == [
            ("Berlin", "2027-06-17", "2027-06-18"),
        ]

    # 3. Reverse order (flight fare recorded first, then links night train) and two fare records with no links call.
    svc_rev = make(None, router=offline)
    f_first = fare_with(
        svc_rev, NIGHT_TRAIN_HAMBURG_CLAIMS[0], quote="165 EUR",
        **{"date": "2027-08-27", "from": "HAM", "to": "DUB"},
    )
    assert "stay" not in f_first
    l_after = query(svc_rev, "links", legs=[{"from": "Basel SBB", "to": "Hamburg Hbf", "date": "2027-08-26", "by": "train"}])
    assert [(n["place"], n["checkin"], n["checkout"]) for n in l_after["stay"]["nights"]] == [
        ("Hamburg", "2027-08-26", "2027-08-27"),
    ]

    # Pure web_evidence (night train sleeper fare containing "room"/"卧铺房" + next-day flight fare, no links call):
    # the sleeper train fare must NOT be misread as a hotel room fare clearing Hamburg's overnight reminder.
    svc_both = make(None, router=offline)
    fare_with(
        svc_both, "ÖBB Nightjet sleeper room 卧铺房 Basel–Hamburg 26.08.2027, 99 EUR", quote="99 EUR",
        **{"date": "2027-08-26", "from": "Basel", "to": "Hamburg"},
    )
    res_both = fare_with(
        svc_both, "Return LHR→JFK 2027-01-01 ignored when structured fields given", quote="165 EUR",
        **{"date": "2027-08-27", "from": "HAM", "to": "DUB"},
    )
    assert [(n["place"], n["checkin"], n["checkout"]) for n in res_both["stay"]["nights"]] == [
        ("Hamburg", "2027-08-26", "2027-08-27"),
    ]


def test_vie_muc_two_cities_same_night_with_from_to_triggers_stay_and_clears_per_city(make, monkeypatch):
    """plansave-e2e round 5 P3: hyphenated `VIE-MUC` claims fail `claim_leg` without `from`/`to` (stay never fires);
    with `from`+`to`+`date`, both Munich and Rome nights fire, and `place="Munich"` clears only Munich."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    legs_data = [
        ("OS111 VIE-MUC 2027-04-09, 1 adult", "89 EUR", "2027-04-09", "VIE", "MUC"),
        ("TP553 MUC-LIS 2027-04-10, 1 adult", "110 EUR", "2027-04-10", "MUC", "LIS"),
        ("AZ185 VIE-FCO 2027-04-09, 1 adult", "95 EUR", "2027-04-09", "VIE", "FCO"),
        ("TP835 FCO-LIS 2027-04-10, 1 adult", "105 EUR", "2027-04-10", "FCO", "LIS"),
    ]

    # Without `from`/`to`: matches main (stay never triggers on hyphenated claims).
    svc_plain = make(None, router=offline)
    for claim_text, quote_text, dep_date, _, _ in legs_data:
        res = fare_with(svc_plain, claim_text, quote=quote_text, date=dep_date)
        assert "stay" not in res

    # With `from`+`to`+`date`: both Munich and Rome appear on 2027-04-09.
    svc = make(None, router=offline)
    last = None
    for claim_text, quote_text, dep_date, origin_arg, dest_arg in legs_data:
        last = fare_with(
            svc, claim_text, quote=quote_text,
            **{"date": dep_date, "from": origin_arg, "to": dest_arg},
        )
    assert [(n["place"], n["checkin"]) for n in last["stay"]["nights"]] == [
        ("Munich", "2027-04-09"), ("Rome", "2027-04-09"),
    ]
    # Recording Munich hotel with `place="Munich"` clears only Munich and leaves Rome.
    after_muc = fare_with(svc, "Hotel Munich 2027-04-09", quote="130 EUR", date="2027-04-09", place="Munich")
    assert [n["place"] for n in after_muc["stay"]["nights"]] == ["Rome"]
    # Recording Rome hotel with `place="ROM"` clears the remaining night.
    after_rom = fare_with(svc, "Hotel Rome 2027-04-09", quote="145 EUR", date="2027-04-09", place="ROM")
    assert "stay" not in after_rom


def test_structured_from_to_handles_ground_cities_lowercase_codes_three_letter_cities_secondary_cities_and_dedup(make, monkeypatch):
    """Structured `from`/`to` works cleanly for ground-only cities (Basel/Bâle), lowercase IATA codes (bud), 3-letter
    city names (Kos->KGS), country-qualified secondary cities (London, CA / Florence, US), and deduplicates only when
    resolved `from` and `to` match."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")

    # 1. Ground-only Basel via aliases ("Bâle" / "Basel")
    svc_basel = make(None, router=offline)
    fare_with(svc_basel, "TGV Paris–Bâle", quote="59 EUR", **{"date": "2027-04-09", "from": "Paris", "to": "Bâle"})
    r_basel = fare_with(svc_basel, "ICE Basel–Munich", quote="49 EUR", **{"date": "2027-04-10", "from": "Basel", "to": "Munich"})
    assert [(n["place"], n["checkin"]) for n in r_basel["stay"]["nights"]] == [("Basel", "2027-04-09")]

    # 2. Lowercase 3-letter IATA codes ("vie", "bud", "lis") and 3-letter city name ("Kos" -> KGS, not KOS)
    svc_codes = make(None, router=offline)
    fare_with(svc_codes, "VIE-BUD", quote="65 EUR", **{"date": "2027-04-09", "from": "vie", "to": "bud"})
    r_bud = fare_with(svc_codes, "BUD-LIS", quote="90 EUR", **{"date": "2027-04-10", "from": "bud", "to": "lis"})
    assert [(n["place"], n["checkin"]) for n in r_bud["stay"]["nights"]] == [("Budapest", "2027-04-09")]

    svc_kos = make(None, router=offline)
    fare_with(svc_kos, "ATH-Kos", quote="75 EUR", **{"date": "2027-04-09", "from": "ATH", "to": "Kos"})
    r_kos = fare_with(svc_kos, "KGS-VIE", quote="110 EUR", **{"date": "2027-04-10", "from": "KGS", "to": "VIE"})
    assert [(n["place"], n["checkin"]) for n in r_kos["stay"]["nights"]] == [("Kos", "2027-04-09")]

    # 3. Country-qualified secondary cities: London, CA (YXU) and Florence, US (FLO) must NOT collapse into LON/FLR.
    svc_yxu = make(None, router=offline)
    fare_with(svc_yxu, "YYZ-YXU", quote="110 CAD", **{"date": "2027-04-09", "from": "YYZ", "to": "London, CA"})
    r_yxu = fare_with(svc_yxu, "YXU-YUL", quote="120 CAD", **{"date": "2027-04-10", "from": "London, CA", "to": "YUL"})
    assert [(n["place"], n["checkin"]) for n in r_yxu["stay"]["nights"]] == [("London", "2027-04-09")]
    keep_yxu = fare_with(svc_yxu, "London UK Hotel", quote="180 GBP", date="2027-04-09", place="LON")
    assert [n["place"] for n in keep_yxu["stay"]["nights"]] == ["London"]
    clear_yxu = fare_with(svc_yxu, "London ON Hotel", quote="130 CAD", date="2027-04-09", place="London, CA")
    assert "stay" not in clear_yxu

    # 4. Same URL & quote with different `from`/`to` are NOT collapsed; equivalent city/code ARE reused.
    svc_dedup = make(None, router=offline)
    base = dict(fares.RECORD["en"]["arguments"], url="https://www.kiwi.com/u/same-search", quote="89 EUR", date="2027-04-09")
    a = asyncio.run(svc_dedup.query("alice", "web_evidence", dict(base, claim="VIE-MUC", **{"from": "Vienna", "to": "Munich"})))
    assert "reused" not in a
    a_equiv = asyncio.run(svc_dedup.query("alice", "web_evidence", dict(base, claim="VIE-MUC", **{"from": "VIE", "to": "MUC"})))
    assert a_equiv["reused"] is True and a_equiv["evidence"]["id"] == a["evidence"]["id"]
    b_diff = asyncio.run(svc_dedup.query("alice", "web_evidence", dict(base, claim="MUC-LIS", **{"from": "MUC", "to": "LIS"})))
    assert "reused" not in b_diff and b_diff["evidence"]["id"] != a["evidence"]["id"]
    c_plain = asyncio.run(svc_dedup.query("alice", "web_evidence", dict(base, claim="VIE-MUC")))
    assert "reused" not in c_plain and c_plain["evidence"]["id"] != a["evidence"]["id"]


def test_same_place_from_to_is_refused_and_cannot_wipe_overnight_while_airport_transfer_works(make, monkeypatch):
    """PR #36 review Probe 1: same-place `from`/`to` (any equivalent spelling) is refused at entry and ignored by
    `stays.claim_leg`/`stays.nights`, so an earlier or same-day degenerate leg never wipes out a real overnight;
    same-city airport transfers (`CDG`->`ORY`) remain valid and preserve the city's overnight stay."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")

    # 1. `stays.claim_leg` safety net ignores same-place structured legs and keeps airport transfers.
    for same_from, same_to in (
        ("BER", "BER"),
        ("Berlin", "BER"),
        ("ber", "BER"),
        ("Basel", "Bâle"),
        ("Florence, US", "FLO"),
        ("London Heathrow", "LHR"),
    ):
        assert stays.claim_leg("ignored", TODAY, date="2027-06-17", origin=same_from, destination=same_to) is None
    assert stays.claim_leg("CDG-ORY", TODAY, date="2027-05-01", origin="CDG", destination="ORY") == (
        "CDG", "ORY", "2027-05-01", None,
    )

    # 2. `stays.nights` safety net: earlier or same-day self-loop (or airport transfer) never hijacks `home`.
    for degenerate in (
        ("Berlin", "BER", "2027-06-16"),
        ("Berlin", "BER", "2027-06-17"),
    ):
        legs = [degenerate, ("Brussels", "Berlin", "2027-06-17", "train"), ("BER", "HEL", "2027-06-18")]
        assert [(n["place"], n["checkin"], n["checkout"]) for n in stays.nights(legs)] == [
            ("Berlin", "2027-06-17", "2027-06-18"),
        ]
    for paris_legs in (
        [("LHR", "CDG", "2027-05-01"), ("CDG", "ORY", "2027-05-01"), ("ORY", "MAD", "2027-05-02")],
        [("CDG", "ORY", "2027-05-01"), ("LHR", "CDG", "2027-05-01"), ("ORY", "MAD", "2027-05-02")],
    ):
        assert [(n["place"], n["checkin"], n["checkout"]) for n in stays.nights(paris_legs)] == [
            ("Paris", "2027-05-01", "2027-05-02"),
        ]

    # 3. End-to-end entry check: Brussels->Berlin + BER->HEL stays intact when same-place fares are attempted.
    svc = make(None, router=offline)
    query(svc, "links", legs=[{"from": "Brussels", "to": "Berlin", "date": "2027-06-17", "by": "train"}])
    r1 = fare_with(svc, "BER-HEL 18.06.2027", quote="120 EUR", **{"date": "2027-06-18", "from": "BER", "to": "HEL"})
    assert [(n["place"], n["checkin"], n["checkout"]) for n in r1["stay"]["nights"]] == [
        ("Berlin", "2027-06-17", "2027-06-18"),
    ]
    for bad_from, bad_to, bad_date in (
        ("Berlin", "BER", "2027-06-16"),
        ("BER", "BER", "2027-06-17"),
        ("ber", "BER", "2027-06-17"),
        ("Basel", "Bâle", "2027-06-16"),
        ("Florence, US", "FLO", "2027-06-16"),
    ):
        with pytest.raises(ValueError, match=r"same place.*omit from/to"):
            fare_with(svc, "Self pass", quote="25 EUR", **{"date": bad_date, "from": bad_from, "to": bad_to})
    # Berlin overnight reminder still fires on another unrelated fare until a room fare clears it.
    r_still = fare_with(svc, "Snack ticket", quote="15 EUR", date="2027-06-16")
    assert [(n["place"], n["checkin"]) for n in r_still["stay"]["nights"]] == [("Berlin", "2027-06-17")]

    # 4. End-to-end same-city airport transfer (`CDG`->`ORY`) is accepted and keeps Paris overnight intact.
    svc_par = make(None, router=offline)
    fare_with(svc_par, "LHR-CDG", quote="90 EUR", **{"date": "2027-05-01", "from": "LHR", "to": "CDG"})
    r_xfer = fare_with(svc_par, "CDG-ORY shuttle", quote="22 EUR", **{"date": "2027-05-01", "from": "CDG", "to": "ORY"})
    assert r_xfer["evidence"]["from"] == "CDG" and r_xfer["evidence"]["to"] == "ORY"
    r_mad = fare_with(svc_par, "ORY-MAD", quote="85 EUR", **{"date": "2027-05-02", "from": "ORY", "to": "MAD"})
    assert [(n["place"], n["checkin"], n["checkout"]) for n in r_mad["stay"]["nights"]] == [
        ("Paris", "2027-05-01", "2027-05-02"),
    ]


def test_structured_leg_end_preserves_airport_type_ground_town_name(make, monkeypatch):
    """Regression for `_structured_leg_end`: a ground town whose flight_places code is only an airport of a bigger
    city (Beauvais -> BVA, airport of PAR, made a ground city here as in the ground-vs-air test above) must keep its
    town name instead of collapsing into BVA/PAR, otherwise the overnight stay in that town vanishes."""
    from tripwright.render import links

    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    original_ground_cities = links.ground_cities()
    original_ground_names = links.ground_names()
    monkeypatch.setattr(links, "ground_cities", lambda: {**original_ground_cities, "beauvais": {"names": ["Beauvais"]}})
    monkeypatch.setattr(links, "ground_names", lambda: {**original_ground_names, "beauvais": "beauvais"})

    assert stays._structured_leg_end("Beauvais") == "Beauvais"
    assert stays.claim_leg("Beauvais to BVA", TODAY, date="2027-06-02", origin="Beauvais", destination="BVA") is None

    svc = make(None, router=offline)
    fare_with(svc, "LHR-PAR", quote="95 EUR", **{"date": "2027-06-01", "from": "London", "to": "Paris"})
    fare_with(svc, "Paris-Beauvais bus", quote="18 EUR", **{"date": "2027-06-02", "from": "Paris", "to": "Beauvais"})
    res = fare_with(svc, "Beauvais-Rome flight", quote="65 EUR", **{"date": "2027-06-03", "from": "Beauvais", "to": "Rome"})
    assert [(n["place"], n["checkin"], n["checkout"]) for n in res["stay"]["nights"]] == [
        ("Paris", "2027-06-01", "2027-06-02"),
        ("Beauvais", "2027-06-02", "2027-06-03"),
    ]


# --- a night ride the host marks with `arrive`: a night planned on board, a room the other way (2026-12-14, -15) ---

NIGHT_BUS = {"from": "Vienna", "to": "Paris", "date": "2027-04-10", "by": "bus", "arrive": "2027-04-11"}
FLY_ON_ARRIVAL = {"from": "CDG", "to": "LHR", "date": "2027-04-11"}


def test_a_night_ride_marked_with_arrive_is_planned_on_board_with_a_room_as_the_other_way(make, monkeypatch):
    """No room once the host has checked the ride's times; else arriving the day before and staying the night is
    another way, priced as usual (2026-12-15: hosts that had not checked the night train skipped the room anyway)."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    answer = query(service, "links", legs=[NIGHT_BUS, FLY_ON_ARRIVAL])
    [night] = answer["stay"]["nights"]
    assert night["on_board"] == dict(origin="Vienna", destination="Paris", date="2027-04-10", arrive="2027-04-11", by="ground")
    assert night["trivago"]["tool"] and night["links"] and night["claim"]  # the room of the other way
    assert answer["stay"]["say"] == (
        '写回答前先定途中这一晚怎么过，不要改成问用户要不要查：Paris 2027-04-10 晚打算在车上过（Vienna → Paris'
        ' 2027-04-10 出发、2027-04-11 到；CDG → LHR 2027-04-11 走）。已核到这一程的班次和到达时间'
        '，这一晚就不用订房，回答里说一句；没核到，就把“前一天到、住一晚”当另一条路，照常查这一晚的房价：① 连着 trivago：照那一晚'
        '的 trivago 原样调（参数已填好）；没连就给那一晚的 links，写明价在页面上。'
        'trivago 一次回约 10 家、带照片，常被截短：截短后留下的那段已有好几家的房价，从中挑两三家就够，不必再取。'
        '② 写进回答的每个房价先记一条：query('
        "kind='web_evidence', arguments=stay.record.arguments)，claim 照那一晚的 claim 填。③ 回答里两条路并列：坐这一程，或前一天到、住一晚（给两三家房价）。")
    assert "stay" not in fare(service, "CDG→LHR 2027-04-11 08:00, 1 adult")  # no reminder for a night on board
    english = stays.say([night], "en")
    assert english == (
        "Before you answer, settle the night on the way; do not offer to look it up later: Paris, the night of 2027-04-10 "
        "planned on board (Vienna → Paris, leaves 2027-04-10, arrives 2027-04-11; leave CDG → LHR 2027-04-11). If you have "
        "checked this ride's departure and arrival times, the night needs no room: say so. If not, take arriving the day "
        "before and staying the night as another way, and price that night as usual: 1. With trivago connected, make the "
        "night's `trivago` call as given (its arguments are filled in); without it, give the night's `links` and say the "
        "price is on the page. trivago answers with about ten properties and their photos and is often cut short: "
        "the part left already has several prices; pick two or three from it, no need to fetch more. 2. Record each "
        "room price you quote first: query(kind='web_evidence', "
        "arguments=stay.record.arguments), with the night's `claim`. 3. In the answer give both ways: this ride, or "
        "arriving the day before with two or three rooms.")


def test_after_the_day_a_night_ride_arrives_the_nights_are_counted_as_ever():
    found = stays.nights([("Vienna", "Paris", "2027-04-10", "ground", "2027-04-11"), ("CDG", "LHR", "2027-04-12", "air")])
    assert [(each["checkin"], each["checkout"], each["nights"], bool(each.get("on_board"))) for each in found] == [
        ("2027-04-10", "2027-04-11", 1, True), ("2027-04-11", "2027-04-12", 1, False)]
    said = stays.say(found)
    assert said.startswith("写回答前先查途中这一晚的房价，不要改成问用户要不要查：Paris 2027-04-11 入住、2027-04-12 退房"
                           "（Vienna → Paris 2027-04-10 出发、2027-04-11 到，CDG → LHR 2027-04-12 走）。")
    assert said.endswith("另有打算在车上或飞机上过的夜：Paris 2027-04-10 晚打算在车上过（Vienna → Paris 2027-04-10 出发、2027-04-11 到；"
                         "CDG → LHR 2027-04-12 走）。已核到那一程的班次和到达时间就不用订房；没核到，就把“前一天到、住一晚”当另一条路，"
                         "照上面①②查那一晚的房价，回答里两条路并列。")
    assert stays.say(found, "en").endswith(
        " Planned on board: Paris, the night of 2027-04-10 planned on board (Vienna → Paris, leaves 2027-04-10, arrives "
        "2027-04-11; leave CDG → LHR 2027-04-12). If you have checked that ride's departure and arrival times, the night "
        "needs no room; if not, take arriving the day before and staying the night as another way: price it with steps 1 "
        "and 2 and give both ways in the answer.")
    booked = stays.nights([("Vienna", "Paris", "2027-04-10", "ground", "2027-04-11"), ("CDG", "LHR", "2027-04-12", "air")],
                          booked={"2027-04-11"})
    assert [each["checkin"] for each in booked] == ["2027-04-10"]  # the plan already sleeps somewhere on the 11th


def test_without_arrive_or_with_arrive_on_its_own_date_the_answer_is_as_before(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    plain = {key: value for key, value in NIGHT_BUS.items() if key != "arrive"}
    before = query(make(None, router=offline), "links", legs=[plain, FLY_ON_ARRIVAL])
    same_day = query(make(None, router=offline), "links", legs=[dict(NIGHT_BUS, arrive="2027-04-10"), FLY_ON_ARRIVAL])
    assert same_day == before and "on_board" not in before["stay"]["nights"][0]
    assert "Paris 2027-04-10 入住、2027-04-11 退房" in before["stay"]["say"]


def test_two_nights_on_board_are_both_named():
    [night] = stays.nights([("Vienna", "Lisbon", "2027-04-10", "ground", "2027-04-12"), ("LIS", "LHR", "2027-04-12", "air")])
    assert night["nights"] == 2
    assert "Lisbon 2027-04-10、2027-04-11 2 晚打算在车上过" in stays.say([night])
    assert "the nights of 2027-04-10 and 2027-04-11 planned on board" in stays.say([night], "en")


def test_a_ride_that_arrives_after_the_next_leg_leaves_says_the_dates_clash():
    """The nights on board are the ones the ride declares; the next leg is named as the clash (2026-12-15 review)."""
    [night] = stays.nights([("Vienna", "Paris", "2027-04-10", "ground", "2027-04-12"), ("CDG", "LHR", "2027-04-11", "air")])
    assert night["clash"] and night["on_board"]["arrive"] == "2027-04-12" and (night["checkout"], night["nights"]) == ("2027-04-12", 2)
    assert stays.say([night]) == ("写回答前先和用户核日期：Paris 2027-04-10、2027-04-11 2 晚打算在车上过（Vienna → Paris 2027-04-10 "
                                  "出发、2027-04-12 到；可 CDG → LHR 2027-04-11 在那之前就走，日期对不上）。")
    assert stays.say([night], "en") == (
        "Before you answer, check the dates with the user: Paris, the nights of 2027-04-10 and 2027-04-11 planned on board "
        "(Vienna → Paris, leaves 2027-04-10, arrives 2027-04-12; but CDG → LHR 2027-04-11 leaves before that: the dates clash).")


def test_a_red_eye_flight_marked_with_arrive_is_a_night_on_the_plane():
    [night] = stays.nights([("JFK", "LHR", "2027-04-10", "air", "2027-04-11"), ("LHR", "CDG", "2027-04-11", "air")])
    assert "London 2027-04-10 晚打算在飞机上过" in stays.say([night]) and night["on_board"]["by"] == "air"


@pytest.mark.parametrize("leg, words", [
    (dict(NIGHT_BUS, arrive="2027-04-09"), "arrive 2027-04-09 is before the leg's date 2027-04-10"),
    (dict(NIGHT_BUS, arrive="2027-04-32"), "arrive is a date, YYYY-MM-DD, got '2027-04-32'"),
    (dict(NIGHT_BUS, arrive="2027-04"), "arrive is a date, YYYY-MM-DD, got '2027-04'"),
    (dict(NIGHT_BUS, arrive="11 April"), "arrive is a date, YYYY-MM-DD, got '11 April'"),
    (dict(NIGHT_BUS, date="2027-04"), "arrive goes with a full date on the leg (YYYY-MM-DD), got date '2027-04'"),
], ids=["before", "day-32", "month", "words", "leg-month"])
def test_a_wrong_arrive_is_refused(make, monkeypatch, leg, words):
    import re

    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    with pytest.raises(ValueError, match=re.escape(words)):
        query(make(None, router=offline), "links", legs=[leg, FLY_ON_ARRIVAL])


def test_arrive_hides_no_other_wrong_argument(make, monkeypatch):
    """A leg date that is no real day is refused with the same words with or without arrive (the review of PR #32)."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    outcomes = []
    for leg in (dict(NIGHT_BUS, date="2027-04-31"), {key: value for key, value in dict(NIGHT_BUS, date="2027-04-31").items() if key != "arrive"}):
        with pytest.raises(ValueError) as refused:
            query(make(None, router=offline), "links", legs=[leg, FLY_ON_ARRIVAL])
        outcomes.append(str(refused.value))
    assert outcomes[0] == outcomes[1]


def test_a_leg_sent_again_with_arrive_counts_as_on_board_for_later_fares(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    plain = {key: value for key, value in NIGHT_BUS.items() if key != "arrive"}
    assert "on_board" not in query(service, "links", legs=[plain, FLY_ON_ARRIVAL])["stay"]["nights"][0]
    assert query(service, "links", legs=[NIGHT_BUS])["stay"]["nights"][0]["on_board"]
    assert "stay" not in fare(service, "CDG→LHR 2027-04-11 08:00, 1 adult")


# --- the 2026-12-15 review of the night ride: nights after it, clashes of one night, a stay with nothing to record ---

def kinds(answer):
    return [(night["place"], night["checkin"], night["checkout"], "on board" if night.get("on_board") else "room",
             bool(night.get("clash"))) for night in (answer.get("stay") or {}).get("nights", [])]


@pytest.mark.parametrize("legs, expected", [
    ([dict(NIGHT_BUS, by="train"), dict(FLY_ON_ARRIVAL, date="2027-04-13")],
     [("Paris", "2027-04-10", "2027-04-11", "on board", False), ("Paris", "2027-04-11", "2027-04-13", "room", False)]),
    ([dict(NIGHT_BUS, to="Lisbon", by="train", arrive="2027-04-12"), {"from": "LIS", "to": "LHR", "date": "2027-04-13"}],
     [("Lisbon", "2027-04-10", "2027-04-12", "on board", False), ("Lisbon", "2027-04-12", "2027-04-13", "room", False)]),
], ids=["B1a-1-on-board-2-rooms", "B1b-2-on-board-1-room"])
def test_the_nights_after_a_ride_are_capped_from_the_day_it_arrives(make, monkeypatch, legs, expected):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    assert kinds(query(make(None, router=offline), "links", legs=legs)) == expected


def test_a_room_after_a_ride_is_not_taken_by_the_plan_sleeping_somewhere_the_day_it_leaves(make, monkeypatch):
    """B1c: the stored plan has a base on 10 April, the day the bus leaves; the room in Paris on the 11th is still told."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(plan_on_the_way(base="hotel"), router=offline)
    answer = query(service, "links", legs=[NIGHT_BUS, dict(FLY_ON_ARRIVAL, date="2027-04-12")])
    assert kinds(answer) == [("Paris", "2027-04-10", "2027-04-11", "on board", False),
                             ("Paris", "2027-04-11", "2027-04-12", "room", False)]
    assert stays.nights([("Vienna", "Paris", "2027-04-10", "ground", "2027-04-11"), ("CDG", "LHR", "2027-04-13", "air")],
                        booked={"2027-04-11"}) == stays.nights(
        [("Vienna", "Paris", "2027-04-10", "ground", "2027-04-11"), ("CDG", "LHR", "2027-04-13", "air")])[:1]


@pytest.mark.parametrize("legs, place, said", [
    ([NIGHT_BUS, dict(FLY_ON_ARRIVAL, date="2027-04-10")], "Paris",
     "Paris 2027-04-10 晚打算在车上过（Vienna → Paris 2027-04-10 出发、2027-04-11 到；可 CDG → LHR 2027-04-10 在那之前就走，日期对不上）"),
    ([{"from": "JFK", "to": "LHR", "date": "2027-04-10", "arrive": "2027-04-11"}, {"from": "LHR", "to": "CDG", "date": "2027-04-10"}],
     "London", "London 2027-04-10 晚打算在飞机上过（JFK → LHR 2027-04-10 出发、2027-04-11 到；可 LHR → CDG 2027-04-10 在那之前就走，日期对不上）"),
], ids=["B2a-night-bus", "B2b-red-eye"])
def test_a_one_night_ride_with_the_next_leg_on_the_day_it_leaves_is_a_clash(make, monkeypatch, legs, place, said):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    answer = query(make(None, router=offline), "links", legs=legs)
    assert kinds(answer) == [(place, "2027-04-10", "2027-04-11", "on board", True)]
    # B4 (2026-12-15 review): only "check the dates", no room step, no trivago call, no record template
    assert answer["stay"]["say"] == f"写回答前先和用户核日期：{said}。"
    assert "trivago" not in answer["stay"]["nights"][0] and "record" not in answer["stay"]


def test_a_clash_with_a_fare_recorded_before_the_links_call_is_said(make, monkeypatch):
    """B2c: the next leg recorded as a fare on 10 April, then the night bus alone to links."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    fare(service, "CDG→LHR 2027-04-10, 1 adult")
    assert kinds(query(service, "links", legs=[NIGHT_BUS])) == [("Paris", "2027-04-10", "2027-04-11", "on board", True)]


def test_a_clash_found_when_the_next_leg_is_recorded_after_links_reaches_the_fare_answer_once(make, monkeypatch):
    """B2d: the bus alone to links (no night yet), then the next leg as a fare: its answer says the dates clash, with
    the night in `stay`; the next fare answer does not say it again."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    alone = query(service, "links", legs=[dict(NIGHT_BUS, arrive="2027-04-12")])  # a ride alone: a night planned on board
    assert kinds(alone) == [("Paris", "2027-04-10", "2027-04-12", "on board", False)]
    first = fare(service, "CDG→LHR 2027-04-11, 1 adult")
    assert kinds(first) == [("Paris", "2027-04-10", "2027-04-12", "on board", True)]
    assert first["say"].endswith("写回答前先和用户核日期：Vienna → Paris 2027-04-10 那一程 2027-04-12 才到，"
                                 "CDG → LHR 2027-04-11 却在那之前就走（见 stay）。")
    assert "stay" not in fare(service, "LHR→CDG 2027-04-20, 1 adult")
    assert stays.reminder(first["stay"]["nights"], "en") == (" Before answering, check the dates with the user: Vienna → Paris "
                                                              "2027-04-10 arrives 2027-04-12, after CDG → LHR 2027-04-11 leaves (see `stay`).")


def test_a_stay_with_only_nights_planned_on_board_keeps_the_record_template_for_the_other_way(make, monkeypatch):
    """Step 2 records the other way's room with it, when the ride is not checked (2026-12-15)."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    board = query(make(None, router=offline), "links", legs=[NIGHT_BUS, FLY_ON_ARRIVAL])["stay"]
    assert list(board) == ["say", "nights", "record"] and board["record"] == fares.RECORD["zh"]
    assert "arguments=stay.record.arguments" in board["say"] and "没核到" in board["say"]
    both = query(make(None, router=offline), "links", legs=[NIGHT_BUS, dict(FLY_ON_ARRIVAL, date="2027-04-12")])["stay"]
    assert list(both) == ["say", "nights", "record"] and both["record"] == fares.RECORD["zh"]


def test_the_english_room_after_a_ride_says_when_it_arrives():
    """M8 of the review: the English line of a room after a night ride."""
    found = stays.nights([("Vienna", "Paris", "2027-04-10", "ground", "2027-04-11"), ("CDG", "LHR", "2027-04-12", "air")])
    assert stays.listing(found[1], "en") == ("Paris, 2027-04-11 to 2027-04-12 (arrive Vienna → Paris 2027-04-10 overnight, "
                                             "on 2027-04-11; leave CDG → LHR 2027-04-12)")


def test_a_red_eye_flight_sent_to_links_with_arrive_is_on_the_plane(make, monkeypatch):
    """M9 of the review: the flight's arrive goes through query(kind="links"), not only stays.nights."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    answer = query(make(None, router=offline), "links", legs=[{"from": "JFK", "to": "LHR", "date": "2027-04-10", "arrive": "2027-04-11"},
                                                              {"from": "LHR", "to": "CDG", "date": "2027-04-12"}])
    assert kinds(answer) == [("London", "2027-04-10", "2027-04-11", "on board", False),
                             ("London", "2027-04-11", "2027-04-12", "room", False)]
    assert answer["stay"]["nights"][0]["on_board"]["by"] == "air" and "London 2027-04-10 晚打算在飞机上过" in answer["stay"]["say"]


@pytest.mark.parametrize("before", [
    {"from": "Wien Hbf", "to": "Paris Gare de Lyon", "date": "2027-04-10", "by": "train"},
    {"from": "vienna", "to": "paris", "date": "2027-04-10", "by": "bus"},
    dict(NIGHT_BUS, arrive="2027-04-10"),
], ids=["stations", "lower-case", "arrive-same-day"])
def test_a_ride_declared_after_the_same_leg_was_sent_otherwise_stays_on_board_for_later_fares(make, monkeypatch, before):
    """The review's first fix-not-block: the leg first sent without a later arrive (spelt another way, or arriving the
    same day), then with it; a later fare does not ask for a room that night."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    query(service, "links", legs=[before, FLY_ON_ARRIVAL])
    assert kinds(query(service, "links", legs=[NIGHT_BUS]))[0][3] == "on board"
    assert "stay" not in fare(service, "CDG→LHR 2027-04-11 08:00, 1 adult")


def test_a_clash_on_a_night_already_told_on_board_is_still_said(make, monkeypatch):
    """links tells the night of 10 April on board (the flight on the 12th); a fare then records a flight on the 11th:
    that clash is new, and the fare answer says it although the night itself was told."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    told = query(service, "links", legs=[dict(NIGHT_BUS, arrive="2027-04-12"), dict(FLY_ON_ARRIVAL, date="2027-04-12")])
    assert kinds(told) == [("Paris", "2027-04-10", "2027-04-12", "on board", False)]
    assert kinds(fare(service, "CDG→LHR 2027-04-11, 1 adult")) == [("Paris", "2027-04-10", "2027-04-12", "on board", True)]


# --- the second review of the night ride: each clash once, a clash only asks to check, a ride alone (2026-12-15) ----

def fare_on(service, origin, destination, date):
    arguments = dict(fares.RECORD["en"]["arguments"], url=f"https://www.kiwi.com/u/{origin}-{destination}-{date}", quote="90 EUR",
                     claim=f"{origin}→{destination} {date}, 1 adult", date=date, **{"from": origin, "to": destination})
    return asyncio.run(service.query("alice", "web_evidence", arguments))


def clashes(answer):
    return [night.get("clash") for night in (answer.get("stay") or {}).get("nights", [])]


def test_a_new_clash_is_said_although_an_older_one_was_told(make, monkeypatch):
    """B3a: a two-night ride clashes with a flight on the 10th (told), the flight is moved to the 12th, then one on the
    11th is looked up: that is a new clash. B3b: a one-night ride, the flight from CDG moved to the 11th, then one from
    ORY on the 10th: new too. A clash told once is not said again in an unrelated fare."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    assert clashes(query(service, "links", legs=[dict(NIGHT_BUS, by="train", arrive="2027-04-12"), dict(FLY_ON_ARRIVAL, date="2027-04-10")])) == [
        ["CDG → LHR 2027-04-10"]]
    assert clashes(query(service, "links", legs=[dict(FLY_ON_ARRIVAL, date="2027-04-12")])) == [None]  # put right: no clash said
    assert clashes(query(service, "links", legs=[dict(FLY_ON_ARRIVAL, date="2027-04-11")])) == [["CDG → LHR 2027-04-11"]]
    assert "stay" not in fare_on(service, "CDG", "LHR", "2027-04-11") and "stay" not in fare_on(service, "LHR", "CDG", "2027-04-20")
    service = make(None, router=offline)
    query(service, "links", legs=[NIGHT_BUS, dict(FLY_ON_ARRIVAL, date="2027-04-10")])
    query(service, "links", legs=[FLY_ON_ARRIVAL])
    assert clashes(query(service, "links", legs=[{"from": "ORY", "to": "MAD", "date": "2027-04-10"}])) == [["ORY → MAD 2027-04-10"]]


def test_the_arrive_sent_last_for_a_leg_counts(make, monkeypatch):
    """B3c: the ride first said to arrive on the 11th, then on the 12th; a flight on the 11th then clashes."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    query(service, "links", legs=[NIGHT_BUS])
    query(service, "links", legs=[dict(NIGHT_BUS, arrive="2027-04-12")])
    answer = fare_on(service, "CDG", "LHR", "2027-04-11")
    assert kinds(answer) == [("Paris", "2027-04-10", "2027-04-12", "on board", True)]


def test_dates_put_right_and_sent_again_do_not_say_the_old_clash(make, monkeypatch):
    """The ride and the flight sent again with the flight's date put right: the old flight stays in the session for 12
    hours, but its clash was told; this answer is the night planned on board."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    query(service, "links", legs=[NIGHT_BUS, dict(FLY_ON_ARRIVAL, date="2027-04-10")])
    again = query(service, "links", legs=[NIGHT_BUS, FLY_ON_ARRIVAL])
    assert kinds(again) == [("Paris", "2027-04-10", "2027-04-11", "on board", False)]
    assert again["stay"]["say"].startswith("写回答前先定途中这一晚怎么过") and "CDG → LHR 2027-04-10" not in again["stay"]["say"]


def test_a_fare_that_finds_a_clash_and_its_stay_say_the_same(make, monkeypatch):
    """B4b: the fare's own say and the stay both ask to check the dates; no room step, no trivago call (zh and en)."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    query(service, "links", legs=[dict(NIGHT_BUS, arrive="2027-04-12")])
    answer = fare_on(service, "CDG", "LHR", "2027-04-11")
    [night] = answer["stay"]["nights"]
    assert "trivago" not in night and "claim" not in night and "record" not in answer["stay"]
    assert answer["say"].endswith("写回答前先和用户核日期：Vienna → Paris 2027-04-10 那一程 2027-04-12 才到，CDG → LHR 2027-04-11 "
                                  "却在那之前就走（见 stay）。")
    assert answer["stay"]["say"] == ("写回答前先和用户核日期：Paris 2027-04-10、2027-04-11 2 晚打算在车上过（Vienna → Paris 2027-04-10 "
                                     "出发、2027-04-12 到；可 CDG → LHR 2027-04-11 在那之前就走，日期对不上）。")
    assert stays.block([night], "en")["say"] == (
        "Before you answer, check the dates with the user: Paris, the nights of 2027-04-10 and 2027-04-11 planned on board "
        "(Vienna → Paris, leaves 2027-04-10, arrives 2027-04-12; but CDG → LHR 2027-04-11 leaves before that: the dates clash).")


@pytest.mark.parametrize("legs", [
    [NIGHT_BUS],
    [{"from": "LHR", "to": "VIE", "date": "2027-04-10"}, NIGHT_BUS],
], ids=["alone", "last-of-two"])
def test_a_ride_with_no_leg_leaving_is_a_night_planned_on_board(make, monkeypatch, legs):
    """D-58 1: 10 of 12 hosts that marked the night train sent it alone; the night is planned on board all the same,
    with the room of the other way, and no leg to leave by."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    answer = query(make(None, router=offline), "links", legs=legs)
    [night] = answer["stay"]["nights"]
    assert "leave" not in night and night["trivago"]["tool"] and night["links"] and night["claim"]
    assert answer["stay"]["record"] == fares.RECORD["zh"]
    assert answer["stay"]["say"] == (
        "写回答前先定途中这一晚怎么过，不要改成问用户要不要查：Paris 2027-04-10 晚打算在车上过（Vienna → Paris 2027-04-10 出发、"
        "2027-04-11 到）。已核到这一程的班次和到达时间，这一晚就不用订房，回答里说一句；没核到，就把“前一天到、住一晚”当另一条路，"
        "照常查这一晚的房价：① 连着 trivago：照那一晚的 trivago 原样调（参数已填好）；没连就给那一晚的 links，写明价在页面上。"
        "trivago 一次回约 10 家、带照片，常被截短：截短后留下的那段已有好几家的房价，从中挑两三家就够，不必再取。"
        "② 写进回答的每个房价先记一条：query(kind='web_evidence', arguments=stay.record.arguments)，claim 照那一晚的 claim 填。"
        "③ 回答里两条路并列：坐这一程，或前一天到、住一晚（给两三家房价）。")
    assert stays.say([night], "en").startswith(
        "Before you answer, settle the night on the way; do not offer to look it up later: Paris, the night of 2027-04-10 "
        "planned on board (Vienna → Paris, leaves 2027-04-10, arrives 2027-04-11). If you have checked")


def test_step_one_says_filled_in_only_when_every_night_to_price_has_coordinates():
    """N10: a room in Paris (coordinates known) and a night planned on board in a town without them: step 1 asks for
    the coordinates, in zh and en."""
    found = stays.nights([("Vienna", "Smallville", "2027-04-10", "ground", "2027-04-11"), ("Smallville", "Paris", "2027-04-11", "ground"),
                          ("CDG", "LHR", "2027-04-12", "air")])
    assert {(night["place"], bool(night.get("on_board"))) for night in found} == {("Smallville", True), ("Paris", False)}
    assert "尖括号里的经纬度先填上那座城中心的" in stays.say(found) and "参数已填好" not in stays.say(found)
    assert "first putting the city centre's coordinates" in stays.say(found, "en")
    assert "its arguments are filled in" not in stays.say(found, "en")


def test_a_clashing_leg_sent_again_is_said_again(make, monkeypatch):
    """The ride and the clashing flight sent again unchanged: the clash is this call's, said again, and the night is
    not offered as one to price."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    legs = [NIGHT_BUS, dict(FLY_ON_ARRIVAL, date="2027-04-10")]
    assert clashes(query(service, "links", legs=legs)) == [["CDG → LHR 2027-04-10"]]
    again = query(service, "links", legs=legs)
    assert clashes(again) == [["CDG → LHR 2027-04-10"]] and again["stay"]["say"].startswith("写回答前先和用户核日期")


# --- the trivago answer (2026-12-15): about ten properties with photos, often cut short; no parameter narrows it -----

TRIVAGO_PARIS = dict(tool="trivago-accommodation-radius-search", arguments=dict(
    latitude=stays.point("Paris")[0], longitude=stays.point("Paris")[1], arrival="2027-04-10", departure="2027-04-11",
    adults=1, rooms=1))


@pytest.mark.parametrize("legs, kind", [
    ([{"from": "Vienna", "to": "Paris", "date": "2027-04-10", "by": "train"}, FLY_ON_ARRIVAL], "room"),
    ([NIGHT_BUS, FLY_ON_ARRIVAL], "on board"),
    ([NIGHT_BUS], "on board"),
], ids=["room", "planned-on-board", "ride-alone"])
def test_the_trivago_prefill_is_the_centre_the_dates_and_one_room_for_every_kind_of_night(make, monkeypatch, legs, kind):
    """The prefill stays as it was: the tool has no count, page, radius or photo switch, and its filters (rating,
    stars, price, amenities) still return ten properties with photos; a filter would only narrow what the user sees."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    [night] = query(make(None, router=offline), "links", legs=legs)["stay"]["nights"]
    assert kinds({"stay": {"nights": [night]}})[0][3] == kind
    assert night["trivago"] == TRIVAGO_PARIS


def test_step_one_of_a_room_says_the_trivago_answer_is_long_and_the_part_left_is_enough():
    """The whole step for a room night, zh and en, with the sentence on the trivago answer after step 1."""
    found = stays.nights([("Vienna", "Paris", "2027-04-10", "ground"), ("CDG", "LHR", "2027-04-11", "air")])
    assert stays.say(found) == (
        "写回答前先查途中这一晚的房价，不要改成问用户要不要查：Paris 2027-04-10 入住、2027-04-11 退房（Vienna → Paris 2027-04-10 到，"
        "CDG → LHR 2027-04-11 走）。总价要把这一晚算进去。① 连着 trivago：照那一晚的 trivago 原样调（参数已填好）；没连就给那一晚的 "
        "links，写明价在页面上。trivago 一次回约 10 家、带照片，常被截短：截短后留下的那段已有好几家的房价，从中挑两三家就够，不必再取。"
        "② 写进回答的每个房价先记一条：query(kind='web_evidence', arguments=stay.record.arguments)，claim 照那一晚的 claim 填。"
        "③ 回答里给两三家，写每晚价还是总价，总价算进这一晚。只有那一段其实第二天才到、凌晨才到，或这一晚在车上、机场过，"
        "才跳过并说一句为什么（日期按各段的出发日算）。")
    assert stays.say(found, "en") == (
        "Before you answer, price the night on the way; do not offer to look it up later: Paris, 2027-04-10 to 2027-04-11 "
        "(arrive Vienna → Paris 2027-04-10, leave CDG → LHR 2027-04-11). The total includes this night. 1. With trivago "
        "connected, make the night's `trivago` call as given (its arguments are filled in); without it, give the night's "
        "`links` and say the price is on the page. trivago answers with about ten properties and their photos and is "
        "often cut short: the part left already has several prices; pick two or three from it, no need to fetch more. "
        "2. Record each room price you quote first: query(kind='web_evidence', arguments=stay.record.arguments), with the "
        "night's `claim`. 3. In the answer give two or three rooms, per night or for the stay, and add the night to the "
        "total. Skip a night only when the leg in fact arrives the next day or after midnight, or the night is spent on a "
        "bus or at an airport, and say why (dates are each leg's departure date).")
