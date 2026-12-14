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


def test_a_refused_links_call_still_counts_its_legs(make, monkeypatch):
    """A ground city the service has no ID for is refused, and the user still goes there."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    with pytest.raises(ValueError, match="No bus and train search city"):
        query(service, "links", legs=[{"from": "Sevilla Santa Justa", "to": "Córdoba", "date": "2027-06-15",
                                       "by": "train"}])
    told = fare(service, "LHR→SVQ, 14 Jun 2027, dep 17:50 arr 21:30, 1 adult")
    assert [(night["place"], night["checkin"]) for night in told["stay"]["nights"]] == [("Sevilla", "2027-06-14")]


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


# --- a night ride, and a night a refused ground leg makes (2026-12-14) ----------------------------------------------

def test_a_night_ride_is_priced_both_ways_and_only_a_next_day_arrival_is_skipped():
    """The step once said both "a night on a bus is skipped" and "price it even for a night train"; it says one thing."""
    paris = [night("Paris", "2027-04-10", "2027-04-11")]
    zh, en = stays.say(paris), stays.say(paris, "en")
    assert "在车上、机场过" not in zh and "on a bus or at an airport" not in en
    assert "这一晚可能在夜车、夜巴上过的，也照样查：夜车和住一晚两条路都标价" in zh
    assert "If the night may be spent on a night train or night bus, price it all the same: give both ways" in en
    assert zh.count("才跳过") == 1 and "只有那一段不是夜车、夜巴，又确实第二天才到或凌晨才到，才跳过" in zh
    assert en.count("Skip") == 1 and "not a night train or bus and in fact arrives the next day or after midnight" in en


def test_a_links_call_with_a_ground_city_it_cannot_search_still_tells_the_night_its_legs_make(make, monkeypatch):
    """Atlantis has no bus and train search ID. Alone, the leg is refused as before; with the flight out of Paris the
    next day, in the same call or recorded before it, the answer gives the night, the flight links and what was left
    out."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    with pytest.raises(ValueError, match="No bus and train search city for 'Atlantis'"):
        query(service, "links", legs=[{"from": "Atlantis", "to": "Paris", "date": "2027-04-10", "by": "bus"}])
    both = query(make(None, router=offline), "links", legs=[{"from": "Atlantis", "to": "Paris", "date": "2027-04-10", "by": "bus"},
                                                           {"from": "CDG", "to": "LHR", "date": "2027-04-11"}])
    assert [(each["place"], each["checkin"]) for each in both["stay"]["nights"]] == [("Paris", "2027-04-10")]
    assert both["not_searched"]["legs"] == ["Atlantis → Paris 2027-04-10"]
    assert both["not_searched"]["why"].startswith("No bus and train search city for 'Atlantis'")
    assert {row["site"] for row in both["links"]} >= {"skyscanner"} and "not_searched" in both["summary"]
    assert "Atlantis → Paris 2027-04-10" in both["summary"]
    assert fare(service, "CDG→LHR 2027-04-11 08:00, 1 adult")["stay"]  # the refused leg above still counts
    later = query(service, "links", legs=[{"from": "Atlantis", "to": "Paris", "date": "2027-04-10", "by": "train"}])
    assert later["links"] == [] and later["not_searched"]["legs"] == ["Atlantis → Paris 2027-04-10"]
    assert [(each["place"], each["checkin"]) for each in later["stay"]["nights"]] == [("Paris", "2027-04-10")]
    assert later["summary"].startswith("这几段的城市没有车票搜索编号，没给链接")


# --- the night a refused ground leg makes: only when the missing ID is the one problem (2026-12-14 review) ---------

FLY_ON = {"from": "CDG", "to": "LIS", "date": "2027-05-11"}
BUS_IN = {"from": "Mittenwald", "to": "Paris", "date": "2027-05-10", "by": "bus"}


@pytest.mark.parametrize("before, arguments", [
    (None, dict(legs=[BUS_IN, {"from": "Paris", "to": "Lyon", "date": "2027-02-30", "by": "train"}, FLY_ON])),
    (None, dict(legs=[BUS_IN, {"from": "Paris", "to": "Lyon", "date": "2027-05", "by": "train"}, FLY_ON])),
    (None, dict(legs=[BUS_IN, FLY_ON], place="Paris", checkin="2027-05-11", checkout="2027-05-10")),
    (dict(legs=[FLY_ON]), dict(legs=[BUS_IN], checkin="2027-05-10")),
    (dict(legs=[FLY_ON]), dict(legs=[BUS_IN], place="", checkin="2027-05-10", checkout="2027-05-11")),
    (None, dict(legs=[{"from": "VIE", "to": "CDG", "date": "2027-05-09"}, {"from": "CDG", "to": "LIS", "date": "2027-05-10"},
                      dict(BUS_IN, date="2027-05-32")])),
    (None, dict(legs=[BUS_IN, {"from": "Kufstein", "to": "Lyon", "date": "2027-05", "by": "train"}, FLY_ON])),
], ids=["kept-leg-bad-day", "kept-leg-month", "checkout-first", "checkin-alone", "empty-place", "unsearched-bad-day",
        "unsearched-month"])
def test_a_ground_city_without_an_id_and_any_other_wrong_argument_is_refused_as_before(make, monkeypatch, before, arguments):
    """The legs put a night in Paris, and one more argument is wrong: the call is refused with the same words as
    when no night is in the legs, never answered."""
    from tripwright.render import links

    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)
    if before:
        query(service, "links", **before)
    with pytest.raises(ValueError) as refused:
        query(service, "links", **arguments)
    assert str(refused.value) == f"Invalid query arguments: {links.NoGroundCity('Mittenwald')}"


def test_a_searchable_ground_leg_keeps_its_links_beside_one_without_an_id(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    answer = query(make(None, router=offline), "links", legs=[
        {"from": "Vienna", "to": "Munich", "date": "2027-04-09", "by": "train"},
        {"from": "Atlantis", "to": "Paris", "date": "2027-04-10", "by": "bus"}, {"from": "CDG", "to": "LHR", "date": "2027-04-11"}])
    assert [(each["place"], each["checkin"]) for each in answer["stay"]["nights"]] == [("Paris", "2027-04-10")]
    ground = [row for row in answer["links"] if row["site"] in ("omio", "flixbus")]
    assert {row["site"] for row in ground} == {"omio", "flixbus"} and all("2027" in row["url"] for row in ground)
    assert "Munich" in next(row["url"] for row in ground if row["site"] == "omio")
    assert "skyscanner" in {row["site"] for row in answer["links"]}
    assert answer["not_searched"]["legs"] == ["Atlantis → Paris 2027-04-10"]


def test_not_searched_names_every_city_without_an_id():
    from tripwright.render import links

    answer = fare_links(dict(legs=[{"from": "Atlantis", "to": "Paris", "date": "2027-04-10", "by": "bus"},
                                   {"from": "Paris", "to": "Lemuria", "date": "2027-04-11", "by": "train"}]), "en")
    assert [(each["place"], each["checkin"]) for each in answer["stay"]["nights"]] == [("Paris", "2027-04-10")]
    assert answer["not_searched"]["legs"] == ["Atlantis → Paris 2027-04-10", "Paris → Lemuria 2027-04-11"]
    assert answer["not_searched"]["why"] == str(links.NoGroundCity("Atlantis", "Lemuria"))
    assert "'Atlantis', 'Lemuria'" in answer["not_searched"]["why"] and answer["links"] == []
