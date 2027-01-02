from __future__ import annotations

import math
import os
import re
import time
import unicodedata
from copy import deepcopy
from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta, timezone

from tripwright.providers.base import (
    GeocodeProvider, Itinerary, Leg, Place, ProviderUnavailable, Sourced,
    TransitProvider, WeatherProvider,
)
from tripwright.evidence import (
    OPENING_HOURS_REMEDY_REASON, READ_FROM, TICKET_APPLICABILITY_REMEDY_REASON, WEB_TARGET_TYPES, WEB_TYPES,
    bind_web_evidence_for_plan, locate, opening_hours_place_matches, opening_hours_record, opening_hours_target,
    outdoor, place_has_price_evidence, place_official_urls, place_verified_hours_urls, request_for, snapshot,
    supports, ticket_applicability_record, ticket_applicability_target, verify_noise_reason, web_record,
)
from tripwright.providers import connections as views
from tripwright.providers.common import request_scope
from tripwright.providers.pages import (
    FetchedPage, PageReader, PageUnavailable, can_adopt_hours_excerpt, can_adopt_price_excerpt, closure_notice,
    extract_page_hours, extract_page_price, hours_excerpt, is_fare_results_url,
    pick_same_origin_link, price_excerpt, public_url, quote_on, validate_verbatim_hours_quote,
)
from tripwright.providers.sources import LIVE, transit as live_transit
from tripwright.providers.openmeteo import OpenMeteoProvider
from datetime import date as Date
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

from tripwright.storage import Store, clock, identifier, now
from tripwright.trip import Model, aware, input_problems, json_type, local_instant, minutes, opening_at, zone


class Target(Model):
    block_id: str | None = None
    anchor_id: str | None = None
    date: str
    fact: Literal["timetable", "hard_node", "weather", "opening_hours", "ticket_applicability"]
    place_id: str | None = None
    draft_id: str | None = None


class WeatherPlace(Model):
    name: str
    lat: float
    lon: float
    id: str | None = None


# What hosts write for a leg's `by` (2026-12-12: one replay sent by="bus" and was refused).
BY = {"air": "air", "flight": "air", "fly": "air", "plane": "air", "ground": "ground", "bus": "ground", "coach": "ground",
      "train": "ground", "rail": "ground", "railway": "ground", "ferry": "ground", "boat": "ground"}


def leg_by(value):
    return BY.get(value.strip().casefold(), value) if isinstance(value, str) else value


class LinkLeg(Model):
    """One leg of a fare search link. A flight (by air, the default): IATA codes or city and airport names, and
    YYYY-MM-DD, or YYYY-MM for Skyscanner's month of prices. By ground (bus and train, Omio and FlixBus): city names and
    YYYY-MM-DD. `by` also takes bus, train, coach, rail, ferry (ground) and flight, plane (air)."""
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    origin: str = Field(alias="from")
    destination: str = Field(alias="to")
    date: str
    by: Annotated[Literal["air", "ground"], BeforeValidator(leg_by)] = "air"
    arrive: str | None = None

    @model_validator(mode="after")
    def _arrive(self):
        """`arrive`, the day the leg arrives as the host declares it (a night bus or train, a red-eye): a full date,
        not before the leg's own full date; the same day is no night ride (2026-12-14)."""
        if self.arrive is None:
            return self
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", self.arrive):
            raise ValueError(f"arrive is a date, YYYY-MM-DD, got {self.arrive!r}")
        try:
            reached = Date.fromisoformat(self.arrive)
        except ValueError:
            raise ValueError(f"arrive is a date, YYYY-MM-DD, got {self.arrive!r}") from None
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", self.date):
            raise ValueError(f"arrive goes with a full date on the leg (YYYY-MM-DD), got date {self.date!r}")
        try:
            left = Date.fromisoformat(self.date)
        except ValueError:
            return self  # the leg's own date is refused where links reads it, in the words it always used
        if reached < left:
            raise ValueError(f"arrive {self.arrive} is before the leg's date {self.date}")
        return self


def solver_clock(value: str) -> str:
    """A clock time the day solver reads: HH:MM, or HH:MM(+1) for the next day."""
    from tripwright.solver.day import ServiceError, mins

    try:
        mins(value)
    except ServiceError as error:
        raise ValueError(error.message) from None
    return value


def solver_date(value: str) -> str:
    try:
        if 2000 <= Date.fromisoformat(value).year <= 2100:
            return value
    except ValueError:
        pass
    raise ValueError("must be an ISO date YYYY-MM-DD between 2000 and 2100")


def solver_zone(value: str) -> str:
    zone(value)
    return value


Clock = Annotated[str, AfterValidator(solver_clock)]
# Where the solver resolves a node: "lat,lon", a stop ID, or a stop name it searches.
Location = Annotated[str, Field(min_length=1)]


class DayStart(Model):
    id: str
    at: Location
    time: Clock
    name: str | None = None


class DayEnd(Model):
    id: str
    at: Location
    by: Clock
    name: str | None = None


class DayCandidate(Model):
    id: str
    at: Location
    priority: Literal["must", "必去", "最建议", "建议", "可选", "3", "2", "1", 3, 2, 1]
    stay: int = Field(ge=1, le=600, description="Minutes to stay.")
    open: Annotated[list[Clock], Field(min_length=2, max_length=2)] | None = Field(default=None, description="['open', 'close'].")
    last_entry: Clock | None = None
    before: str | None = Field(default=None, description="ID of a candidate or the end this one must precede.")
    name: str | None = None


def departure(value: list[str]) -> list[str]:
    for position in (0, 1):
        try:
            solver_clock(value[position])
        except ValueError as error:
            raise ValueError(f"item {position}: {error}") from None
    return value


class DayOverride(Model):
    # "from" is the wire name; "from_" is what a model dump without aliases writes, so both are read.
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    from_: str = Field(alias="from")
    to: str
    minutes: int | None = Field(default=None, ge=0, le=1440)
    deps: list[Annotated[list[str], Field(min_length=2, max_length=3), AfterValidator(departure)]] = Field(
        default_factory=list, description="Departures [departure HH:MM, arrival HH:MM, optional label].")
    label: str | None = None


class SolverDay(Model):
    """The whole-day solver's input (query transit action=plan_day). The same model gives the MCP schema and the
    service's check, so a wrong nested shape is refused at the boundary with its path, not inside the solver."""
    day: Annotated[str, AfterValidator(solver_date)]
    timezone: Annotated[str, AfterValidator(solver_zone)]
    pace: str | None = None
    start: DayStart
    end: DayEnd
    candidates: list[DayCandidate] = Field(default_factory=list)
    overrides: list[DayOverride] = Field(default_factory=list)


class Arguments(BaseModel):
    """The shape of query arguments. Fields not named here pass through unchanged, as before."""
    model_config = ConfigDict(extra="allow")
    action: Literal["stops", "plan_day"] | None = None
    text: str | None = None
    limit: int | None = None
    origin: str | None = None
    destination: str | None = None
    when: str | None = Field(default=None, description=(
        "transit: ISO time with its UTC offset (2027-03-15T18:00+01:00), or without one and arguments.timezone set."))
    arrive_by: bool | None = None
    fresh: bool | None = None
    place: WeatherPlace | None = Field(default=None, description=(
        "weather and opening: a stored place (ID or name), a city/place name, or {name,lat,lon}; links: the town or area of a stay, a name "
        "as the booking sites should search it (Booking.com, Airbnb; Hostelworld and Vio for a city they have an ID for); "
        "web_evidence (type='fare', stays): the stay's city name or IATA city code (e.g. 'Munich', 'MUC')."))
    date: str | None = Field(default=None, description=(
        "YYYY-MM-DD. web_evidence (type='fare'): the fare's date (departure date for a flight/train/bus, check-in date "
        "for a stay); also used by weather, opening and latest_departure."))
    from_: str | None = Field(default=None, alias="from", description=(
        "web_evidence (type='fare', flight/train/bus leg): the leg's departure city/airport name or 3-letter IATA code "
        "(e.g. 'BER', 'Berlin', 'London Heathrow', 'Basel')."))
    to: str | None = Field(default=None, description=(
        "web_evidence (type='fare', flight/train/bus leg): the leg's arrival city/airport name or 3-letter IATA code "
        "(e.g. 'HEL', 'Helsinki', 'Hamburg')."))
    lat: float | None = None
    lon: float | None = None
    km: float | None = None
    target: Target | None = None
    day: SolverDay | None = None
    idempotency_key: str | None = None
    timeout: float | None = Field(default=None, gt=0)
    timezone: Annotated[str, AfterValidator(solver_zone)] | None = Field(default=None, description=(
        "IANA zone of the local times in the answer; default: the trip's."))
    # latest_departure (A5)
    anchor_id: str | None = Field(default=None, description=(
        "latest_departure: the hard node to reach; its time, buffer_minutes and deadline (external, plan) set the target."))
    by: str | None = Field(default=None, description=(
        "latest_departure without an anchor: be AT the destination by this time — an arrival deadline at the "
        "destination, not a vehicle's boarding time at a station on the way (for that use board_at). ISO with offset, "
        "or HH:MM with date."))
    board_at: str | None = Field(default=None, description=(
        "latest_departure: catch the vehicle boarding at this time AT the destination stop (a boarding time there, not "
        "an arrival deadline). ISO with offset, or HH:MM with date."))
    deadline: Literal["external", "plan"] | None = Field(default=None, description=(
        "latest_departure with `by`: external = an operator's limit; plan = the plan's own target. Omitted: not marked."))
    external_deadline: str | None = Field(default=None, description=(
        "latest_departure for a plan target: the external limit behind it, an anchor ID or a time. Default: the "
        "trip's earliest external anchor within 12 hours after the target at the same place."))
    after: str | None = Field(default=None, description=(
        "latest_departure: search departures from this time (ISO with offset, or HH:MM with date). Default: now, "
        "and not earlier than 4 hours before the target."))
    # transit continuous window (A9)
    until: str | None = Field(default=None, description=(
        "transit: every departure from `when` up to this time (ISO with offset, or HH:MM with date; an HH:MM earlier "
        "than `when` means the next day). The service pages on from the last departure found until the results pass "
        "`until` or the data ends, one route search of the daily budget per page, and answers with the continuous "
        "coverage, one sentence per departure and a summary. For \"the last ones tonight\": until the day's end. A long "
        "window lists 10 departures in full at a time (the summary names them all); `page` says how to get the rest."))
    offset: Annotated[int, Field(strict=True, ge=0)] | None = Field(default=None, description=(  # strict: "3", 1.5, true refused
        "transit with until: list departures in full from this position on (the answer's page.next_offset); the same "
        "search comes from its 30-minute cache, no new route search. saved with list: pages the group."))
    # web_evidence (A5)
    url: str | None = Field(default=None, description="web_evidence: the page's address (http or https).")
    quote: Annotated[str, Field(min_length=1, max_length=2000)] | None = Field(default=None, description=(
        "web_evidence: the sentence as written on the page, verbatim, in its own language."))
    claim: Annotated[str, Field(min_length=1, max_length=1000)] | None = Field(default=None, description=(
        "web_evidence: what the quote is to support, e.g. 'The document desk closes 40 minutes before departure'."))
    type: Literal["rule", "opening_hours", "event", "place", "price", "fare", "other"] | None = Field(default=None, description=(
        "web_evidence: what kind of fact the quote states. fare = a ticket or room price found for given dates, current "
        "for 12 hours; the service fetches no fare page. price = a standing price (an entrance fee, a pass), current "
        "for 30 days."))
    read_from: Literal["page", "search_snippet", "connector"] | None = Field(default=None, description=(
        "web_evidence: page = read on the page itself (default); search_snippet = only a search result's snippet "
        "was read, which is recorded but never counts as checked; connector = the answer of another tool the app has "
        "connected (e.g. Kiwi.com's search-flight): url is the booking link it gave, quote the line it returned; the "
        "service fetches nothing."))
    check_quote: bool | None = Field(default=None, description=(
        "web_evidence: false skips the service's one fetch of the page to look for the quote."))
    detail: Literal["compact", "full"] | None = Field(default=None, description=(
        "latest_departure: compact (default) gives the first choice, the fallback, the first later ones, the window and "
        "the summary in about 10 KB; full adds every connection and every leg time. The evidence keeps the full result."))
    # links (2026-12-12)
    legs: list[LinkLeg] | None = Field(default=None, description=(
        "links: the flights, each {from, to, date}: IATA codes (LHR, LON) or city and airport names (London, "
        "London Heathrow; the service turns them into codes and says which), and YYYY-MM-DD, or YYYY-MM for a month of "
        "prices. One leg is one way; two legs, the second back to the first's origin, are a return; anything else is "
        "an open jaw (up to 6 legs). by=\"ground\" makes a leg a bus and train search (Omio, FlixBus) between two cities "
        "named in words, e.g. Paris to Vienna, each leg its own search; an unlisted place is reported under unlinked. "
        "A leg that arrives on a later day (a night bus or train, a red-eye flight) takes arrive, YYYY-MM-DD: its night "
        "is planned on board, with a room as the other way while the ride is not checked."))
    checkin: str | None = Field(default=None, description="links: a stay's first night, YYYY-MM-DD.")
    checkout: str | None = Field(default=None, description="links: the day a stay ends, YYYY-MM-DD.")
    adults: int | None = Field(default=None, ge=1, le=9, description="links: adults travelling; default 1.")
    rooms: int | None = Field(default=None, ge=1, le=9, description="links: rooms for a stay; default 1.")
    currency: str | None = Field(default=None, description="links: the currency the pages should show, e.g. SEK; "
                                                           "default: the site's own choice.")
    # open_places (A7)
    near: str | None = Field(default=None, description=(
        "open_places: where to measure from: a place of the trip (ID or name) or 'lat,lon'."))
    at: str | None = Field(default=None, description=(
        "open_places: open at this time (ISO with offset, or HH:MM with date); default now."))


REQUIRED = {("transit", None): ("origin", "destination", "when"), ("transit", "stops"): ("text",),
            ("transit", "plan_day"): ("day", "idempotency_key"), ("weather", None): ("place", "date"),
            ("nearby", None): ("lat", "lon"), ("geocode", None): ("text",),
            ("latest_departure", None): ("origin", "destination"), ("web_evidence", None): ("url", "quote", "claim", "type"),
            ("open_places", None): ("near",)}
# A web check's time is the service's clock: a time the host writes is refused, not stored.
LOOKUPS = ("transit", "latest_departure", "weather")  # stored lookups that query(kind="saved") finds again
SAVED_IDS = 16  # entries one query(kind="saved", arguments={ids}) returns
HOST_TIMES = ("fetched_at", "checked_at", "recorded_at", "at", "time", "valid_until")
SHAPES = {"arguments.target": "{block_id or anchor_id, date, fact, optional place_id and draft_id}",
          "arguments.place": "{name, lat, lon}", "arguments.day": "{day, timezone, start, end, candidates}",
          "arguments.day.start": "{id, at, time}", "arguments.day.end": "{id, at, by}",
          "arguments.day.candidates.*": "{id, at, priority, stay, optional open, last_entry, before, name}",
          "arguments.day.overrides.*": "{from, to, optional minutes, deps}"}


def inline(schema: dict) -> dict:
    """A model's JSON schema with its $defs inlined, to nest it inside another schema (a tool's argument)."""
    definitions = schema.get("$defs", {})

    def walk(value):
        if isinstance(value, dict):
            if "$ref" in value:
                return walk(definitions[value["$ref"].rsplit("/", 1)[1]])
            return {key: walk(entry) for key, entry in value.items() if key != "$defs"}
        if isinstance(value, list):
            return [walk(entry) for entry in value]
        return value

    return walk(schema)


def arguments_schema() -> dict:
    return inline(Arguments.model_json_schema(by_alias=True))


def checked_arguments(kind: str, arguments, plan: dict | None = None) -> dict:
    """Validate arguments, resolving stored place names before the provider sees them."""
    if not isinstance(arguments, dict):
        raise ValueError(f"arguments must be an object, got {json_type(arguments)}")
    arguments = {key: value for key, value in arguments.items() if not (key == "target" and value in ({}, None))}
    for key in ("origin", "destination", "near"):
        value = arguments.get(key)
        if isinstance(value, dict):
            point = WeatherPlace.model_validate(value)
            arguments[key] = f"{point.lat},{point.lon}"
    named_place = None
    if kind in ("weather", "opening") and isinstance(arguments.get("place"), str):
        said = arguments["place"].strip()
        if not said:
            raise ValueError("Invalid query arguments: arguments.place must be a non-empty stored ID/name, city/place name, "
                             "or {name,lat,lon}")
        found = _match_trip_place(plan, said)
        if found is not None and found.get("coords"):
            arguments["place"] = dict(name=found.get("name_local") or found["name"], lat=found["coords"][0], lon=found["coords"][1],
                                      id=found["id"])
        else:
            named_place = (found.get("name_local") or found["name"]) if found is not None else said
            arguments = {key: value for key, value in arguments.items() if key != "place"}
    stay = None  # links: a stay's place is a name for the booking site, not a stored place
    if kind == "links" and isinstance(arguments.get("place"), str):
        stay, arguments = arguments["place"], {key: value for key, value in arguments.items() if key != "place"}
    has_web_place = kind == "web_evidence" and "place" in arguments and arguments["place"] is not None
    fare_place_raw = arguments["place"] if has_web_place else None
    has_web_from = kind == "web_evidence" and "from" in arguments and arguments["from"] is not None
    fare_from_raw = arguments["from"] if has_web_from else None
    has_web_to = kind == "web_evidence" and "to" in arguments and arguments["to"] is not None
    fare_to_raw = arguments["to"] if has_web_to else None
    has_bad_fare_read_from = (
        kind == "web_evidence" and arguments.get("type") == "fare"
        and "read_from" in arguments and arguments["read_from"] is not None
        and arguments["read_from"] not in READ_FROM
    )
    fare_read_from_raw = arguments["read_from"] if has_bad_fare_read_from else None
    if has_web_place or has_web_from or has_web_to or has_bad_fare_read_from:
        drop = {name for name, flag in (
            ("place", has_web_place), ("from", has_web_from), ("to", has_web_to),
            ("read_from", has_bad_fare_read_from),
        ) if flag}
        arguments = {key: value for key, value in arguments.items() if key not in drop}
    try:
        parsed = Arguments.model_validate(arguments)
    except ValidationError as error:
        raise ValueError("Invalid query arguments: " + "; ".join(input_problems(error, "arguments", SHAPES))) from None
    problems = []
    if parsed.target is not None and kind in ("latest_departure", "open_places", "links"):
        problems.append(f"arguments.target binds transit, weather or opening_hours web_evidence to a plan fact; {kind} does not take it"
                        + (" (use arguments.anchor_id)" if kind == "latest_departure" else ""))
    if parsed.target is None or kind == "web_evidence":
        problems += [
            f"arguments.{name} is required"
            for name in REQUIRED.get((kind, parsed.action), ())
            if arguments.get(name) is None and not (name == "place" and named_place is not None)
        ]
    if parsed.target is not None and bool(parsed.target.block_id) == bool(parsed.target.anchor_id):
        problems.append("arguments.target needs exactly one of block_id or anchor_id")
    given = [name for name in ("anchor_id", "by", "board_at") if getattr(parsed, name) is not None]
    if kind == "latest_departure" and "by" in given and "board_at" in given:
        problems.append("arguments takes one of by (an arrival deadline at the destination) or board_at (a vehicle's "
                        "boarding time at the destination stop), not both; with neither, nor anchor_id, the service "
                        "answers tonight's last connection to the destination")
    # A10: latest_departure without a deadline is tonight's last connection; `until` then ends "tonight"
    last_connection = kind == "latest_departure" and not given
    if parsed.until is not None and (kind != "transit" or parsed.action is not None) and not last_connection:
        problems.append("arguments.until goes with query(kind=\"transit\") without an action (every departure from `when` "
                        "up to `until`), or with latest_departure without anchor_id, by and board_at (tonight's last "
                        "connection, searched up to `until`)")
    if parsed.until is not None and parsed.arrive_by:
        problems.append("arguments.until and arguments.arrive_by do not go together: until pages departures forward "
                        "from `when`")
    fare_place_val = None
    fare_from_val = None
    fare_to_val = None
    if kind == "web_evidence":
        problems += [f"arguments.{name}: the service records the time of a web check itself; do not send it"
                     for name in HOST_TIMES if name in arguments]
        url_ok = parsed.url is not None
        if parsed.url is not None:
            try:
                public_url(parsed.url)
            except ValueError as error:
                url_ok = False
                problems.append(f"arguments.url {error}, got {parsed.url!r}")
        if has_bad_fare_read_from:
            got = repr(fare_read_from_raw) if isinstance(fare_read_from_raw, str) else json_type(fare_read_from_raw)
            problems.append(
                f"arguments.read_from must be 'page', 'search_snippet' or 'connector', got {got}: "
                "web_evidence is only for fares from a web page (read_from='page', with url) or a connected tool "
                "(read_from='connector', with url); a user-reported price without a URL is already kept by turn — "
                "put it in the plan via propose (e.g. bookings[].fares[] or changes.facts) instead of web_evidence"
            )
        valid_date = False
        if parsed.date is not None:
            date_text = parsed.date.strip()
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_text):
                try:
                    Date.fromisoformat(date_text)
                    valid_date = True
                except ValueError:
                    pass
            if valid_date:
                parsed.date = date_text
            else:
                problems.append(
                    f"arguments.date must be YYYY-MM-DD (e.g. '2027-04-02': departure date for a flight/train/bus, "
                    f"check-in date for a stay), got {parsed.date!r}"
                )
        # Tracking links for fares are resolved in QueryRouter._web (unwrapping whole Awin→FlixBus links, or replacing
        # cut/made-up links with the service's prefilled search page / dropping unusable links without refusing the fare).
        if parsed.target is not None:
            expected_type = WEB_TARGET_TYPES.get(parsed.target.fact)
            if expected_type is None:
                problems.append(
                    f"arguments.target.fact on web_evidence must be 'opening_hours' or 'ticket_applicability', got {parsed.target.fact!r}"
                )
            elif parsed.type is not None and parsed.type != expected_type:
                problems.append(
                    f"arguments.target with fact={parsed.target.fact!r} on web_evidence requires type={expected_type!r}; "
                    f"omit target or set type={expected_type!r}"
                )
            if parsed.target.anchor_id is not None:
                problems.append(
                    "arguments.target on web_evidence requires block_id (binds to a planned block, not an anchor)"
                )
            if parsed.date is not None and valid_date and parsed.date != parsed.target.date:
                problems.append(
                    f"arguments.date ({parsed.date!r}) does not match arguments.target.date ({parsed.target.date!r})"
                )
        if has_web_place:
            if parsed.type in ("opening_hours", "price"):
                if not isinstance(fare_place_raw, str) or not fare_place_raw.strip():
                    problems.append(
                        f"arguments.place on {parsed.type} web_evidence must be a non-empty place name string, "
                        f"got {json_type(fare_place_raw)}"
                    )
                else:
                    fare_place_val = fare_place_raw.strip()
            elif parsed.type is not None and parsed.type != "fare":
                problems.append(
                    "arguments.place on web_evidence is only for type='fare' (room fares); omit place or set type='fare'"
                )
            elif not isinstance(fare_place_raw, str):
                problems.append(
                    f"arguments.place must be a city name or 3-letter IATA city code string (e.g. 'Munich' or 'MUC'), "
                    f"got {json_type(fare_place_raw)}"
                )
            elif parsed.type == "fare":
                from tripwright.render import links
                try:
                    links.fare_place(fare_place_raw)
                    fare_place_val = fare_place_raw.strip()
                except links.UnmatchedPlace:
                    fare_place_val = fare_place_raw.strip()
                except ValueError as error:
                    problems.append(str(error))
        if has_web_from or has_web_to:
            if parsed.type is not None and parsed.type != "fare":
                named_fields = "from/to" if has_web_from and has_web_to else ("from" if has_web_from else "to")
                problems.append(
                    f"arguments.{named_fields} on web_evidence is only for type='fare' (flight/train/bus fares); "
                    f"omit from/to or set type='fare'"
                )
            else:
                from tripwright.render import links
                resolved_ends: dict[str, str] = {}
                resolved_codes: dict[str, str] = {}
                for field_name, present, raw_val in (("from", has_web_from, fare_from_raw), ("to", has_web_to, fare_to_raw)):
                    if not present:
                        continue
                    if not isinstance(raw_val, str):
                        problems.append(
                            f"arguments.{field_name} must be a city/airport name or 3-letter IATA code string "
                            f"(e.g. 'Berlin' or 'BER'), got {json_type(raw_val)}; omit from/to to record the fare "
                            f"anyway, or pass a city/airport name or 3-letter IATA code"
                        )
                    elif parsed.type == "fare":
                        try:
                            resolved_codes[field_name] = links.fare_place(raw_val, field=field_name)
                            resolved_ends[field_name] = raw_val.strip()
                        except links.UnmatchedPlace:
                            # Keep the fare instead of dropping it: unrecognized towns or bare stations are stored
                            # verbatim and surfaced in the response's `unmatched` list.
                            resolved_ends[field_name] = raw_val.strip()
                        except ValueError as error:
                            problems.append(str(error))
                if has_web_from != has_web_to:
                    present_name = "from" if has_web_from else "to"
                    missing_name = "to" if has_web_from else "from"
                    problems.append(
                        f"arguments.{present_name} and arguments.{missing_name} must be given together for a leg fare "
                        f"(missing arguments.{missing_name}); pass both from and to, or omit from/to to record the fare anyway"
                    )
                elif ("from" in resolved_codes and "to" in resolved_codes
                      and resolved_codes["from"] == resolved_codes["to"]):
                    problems.append(
                        f"arguments.from ({resolved_ends['from']!r}) and arguments.to ({resolved_ends['to']!r}) "
                        f"resolve to the same place ({resolved_codes['from']}); pass two different city or airport "
                        f"names or 3-letter IATA codes for a travel leg, use arguments.place for a stay, or omit "
                        f"from/to to record the fare anyway"
                    )
                elif ("from" in resolved_ends and "to" in resolved_ends
                      and "from" not in resolved_codes and "to" not in resolved_codes
                      and links.folded(resolved_ends["from"]) == links.folded(resolved_ends["to"])):
                    problems.append(
                        f"arguments.from ({resolved_ends['from']!r}) and arguments.to ({resolved_ends['to']!r}) "
                        f"name the same place; pass two different places for a travel leg, use arguments.place for a "
                        f"stay, or omit from/to to record the fare anyway"
                    )
                if has_web_place:
                    problems.append(
                        "arguments.place (for a room fare) and arguments.from/to (for a flight/train/bus leg) do not "
                        "go together; pass place for a stay, or from and to for a travel leg (or omit them to record the fare anyway)"
                    )
                fare_from_val = resolved_ends.get("from")
                fare_to_val = resolved_ends.get("to")
    if problems:
        raise ValueError("Invalid query arguments: " + "; ".join(problems))
    extra = {}
    if stay is not None:
        extra["place"] = stay
    elif named_place is not None:
        extra["place"] = named_place
    elif fare_place_val is not None:
        extra["place"] = fare_place_val
    if fare_from_val is not None:
        extra["from"] = fare_from_val
    if fare_to_val is not None:
        extra["to"] = fare_to_val
    return dict(parsed.model_dump(exclude_none=True, by_alias=True), **extra)


def json_value(value):
    if is_dataclass(value):
        return json_value(asdict(value))
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: json_value(element) for key, element in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(element) for element in value]
    return value


def synthetic(value) -> Sourced:
    fetched = clock()
    return Sourced(value=value, source="demo:synthetic — fictional data, not for travel", fetched_at=fetched,
                   valid_until=fetched + timedelta(minutes=5), notes=["Synthetic data cannot verify a critical fact."])


class DemoTransit:
    async def stops(self, text: str, *, limit: int = 8):
        return synthetic([Place(text + " (fictional stop)", 59.91, 10.75, "demo-stop")][:limit])

    async def plan(self, origin: Place | str, destination: Place | str, when: datetime, *, arrive_by: bool = False, limit: int = 5):
        departure = when - timedelta(minutes=25) if arrive_by else when
        return synthetic([Itinerary([Leg("rail", str(origin), str(destination), departure, departure + timedelta(minutes=25), "DEMO")])][:limit])

    async def walk_minutes(self, origin: Place, destinations: list[Place]):
        return synthetic([15 for destination in destinations])


class DemoWeather:
    async def day(self, place: Place, date: str):
        return synthetic({"date": date, "place": place.name, "summary": "Fictional dry weather", "temperature_c": 14})


class DemoGeocode:
    async def search(self, text: str, *, limit: int = 5):
        return synthetic([Place(text + " (fictional result)", 59.91, 10.75, "demo-place")][:limit])


# --- latest departure (A5) ------------------------------------------------------------------------------------------

LOOKBACK = timedelta(hours=4)  # by default the search starts at most this long before the target
LINK_HOURS = 12  # a plan target's external limit is looked for this far after it
PAGES = 6  # departure searches, each from the last departure found, until the results pass the limit
DEADLINE_WORDS = {"zh": dict(external="外部截止", plan="计划目标", unmarked="没标是外部截止还是计划目标", board="上车时刻"),
                  "en": dict(external="external deadline", plan="plan target", unmarked="not marked external or plan",
                             board="boarding time")}


def moment(value: str, day: str | None, tz: ZoneInfo, name: str) -> datetime:
    """An ISO time with offset, or HH:MM on `day` in the trip's zone."""
    try:
        if len(value) == 5 and value[2] == ":":
            minutes(value)
            if not day:
                raise ValueError
            found = local_instant(day, value, tz.key)
            if found is None:
                raise ValueError
            return found
        return aware(value)
    except ValueError:
        raise ValueError(f"Invalid query arguments: arguments.{name} must be an ISO time with offset, or HH:MM with "
                         f"arguments.date, got {value!r}") from None


def match_place(plan: dict | None, value: str) -> dict | None:
    """The trip's place a lookup's origin or destination names (A7): its ID, or its name or local name, alone or before
    an address ("Blockfabrik, Schloßgasse 10-12"); only places with a stop or coordinates. A matched place is looked up
    by what the trip stores, so an address is never geocoded to somewhere else."""
    places = [place for place in (plan or {}).get("places", []) if place.get("transit_id") or place.get("coords")]
    exact = next((place for place in places if place["id"] == value), None)
    if exact or re.fullmatch(r"\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*", value):
        return exact
    said = re.sub(r"\s+", " ", value.casefold()).strip()
    head = name_head(said)
    names = [(re.sub(r"\s+", " ", name.casefold()).strip(), place) for place in places
             for name in {place.get("name_local", ""), place.get("name", "")} if name]
    found = [(len(name), place) for name, place in names if name in (said, head)]
    if found:
        return max(found, key=lambda pair: pair[0])[1]
    # A11: “Kletterhalle Nordbahn” names the stored “Kletterhalle Nordbahn, Beispielgasse 1” (the replay geocoded such a
    # gym's name to a stop in another country); a head two places share names neither
    heads = {place["id"]: place for name, place in names if name_head(name) in (said, head)}
    return next(iter(heads.values())) if len(heads) == 1 else None


def name_head(name: str) -> str:
    """A name before its address or note: “kletterhalle nordbahn, beispielgasse 1” → “kletterhalle nordbahn”."""
    return re.split(r"\s*[,，(（–—]\s*|\s+-\s+", name)[0].strip()


def _fold_name(text: str) -> str:
    """Collapse whitespace, strip combining diacritics and case-fold for stored-place matching."""
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", plain.casefold()).strip()


def _name_tokens(text: str) -> list[str]:
    return [tok for tok in re.split(r"[^0-9a-z\u4e00-\u9fff]+", _fold_name(text)) if tok]


_GENERIC_PLACE_WORDS = frozenset({
    "hotel", "hostel", "motel", "inn", "resort", "airbnb", "apartment", "room",
    "cafe", "coffee", "restaurant", "bistro", "bar", "pub", "bakery", "diner",
    "museum", "gallery", "park", "garden", "station", "airport", "terminal", "port",
    "hall", "gym", "center", "centre", "house", "club", "shop", "store", "market",
    "square", "platz", "strasse", "street", "road", "bridge", "tower", "castle",
    "church", "palace", "theater", "theatre", "cinema", "zoo", "beach", "lake",
    "mountain", "hill", "north", "south", "east", "west", "nord", "sud", "ost",
    "old", "new", "grand", "central", "city", "town", "main",
    "酒店", "旅馆", "青旅", "民宿", "饭店", "餐厅", "餐馆", "咖啡馆", "咖啡店",
    "博物馆", "美术馆", "公园", "车站", "火车站", "机场", "岩馆", "攀岩馆", "商店", "市场",
})


def _match_trip_place(plan: dict | None, value: str) -> dict | None:
    """Match a stored place of the current trip for `weather` and `opening` before geocoding:
    1) exact `match_place` (ID/name/local name/head for places with coords/transit_id);
    2) exact ID, full name, local name, alias or `name_head` across all stored places (including those without coords yet);
    3) unique short form (token prefix, then contiguous token subsequence / non-ASCII substring of `name_head`),
       never matching trip area names or bare generic venue nouns, and never guessing when two or more stored places match."""
    found = match_place(plan, value)
    if found is not None:
        return found
    places = list((plan or {}).get("places", []))
    if not places or re.fullmatch(r"\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*", value):
        return None
    exact_id = [place for place in places if place.get("id") == value]
    if len(exact_id) == 1:
        return exact_id[0]
    said = _fold_name(value)
    if not said:
        return None
    said_head = _fold_name(name_head(value))

    def labels_of(place: dict) -> list[str]:
        raw = [place.get("name_local") or "", place.get("name") or "", *(place.get("aliases") or [])]
        return [label for label in dict.fromkeys(str(item).strip() for item in raw if isinstance(item, str) and item.strip())]

    exact_hits = {
        place["id"]: place
        for place in places
        for label in labels_of(place)
        if _fold_name(label) in (said, said_head) or _fold_name(name_head(label)) in (said, said_head)
    }
    if exact_hits:
        return next(iter(exact_hits.values())) if len(exact_hits) == 1 else None

    area_names = {
        _fold_name(area)
        for area in [*(plan.get("areas") or []), *(place.get("area") for place in places)]
        if isinstance(area, str) and area.strip()
    }
    if said in area_names:
        return None
    q_tokens = _name_tokens(said)
    q_compact = said.replace(" ", "")
    if said.isascii():
        if not q_tokens or sum(len(tok) for tok in q_tokens) < 3:
            return None
        if len(q_tokens) == 1 and q_tokens[0] in _GENERIC_PLACE_WORDS:
            return None
    elif len(q_compact) < 2 or q_compact in _GENERIC_PLACE_WORDS:
        return None

    prefix_hits: dict[str, dict] = {}
    for place in places:
        for label in labels_of(place):
            head_folded = _fold_name(name_head(label))
            if said.isascii():
                h_tokens = _name_tokens(head_folded)
                if len(q_tokens) <= len(h_tokens) and h_tokens[:len(q_tokens)] == q_tokens:
                    prefix_hits[place["id"]] = place
                    break
            elif head_folded.replace(" ", "").startswith(q_compact):
                prefix_hits[place["id"]] = place
                break
    if prefix_hits:
        return next(iter(prefix_hits.values())) if len(prefix_hits) == 1 else None

    if said.isascii() and len(q_tokens) == 1 and len(q_tokens[0]) < 4:
        return None
    sub_hits: dict[str, dict] = {}
    for place in places:
        for label in labels_of(place):
            head_folded = _fold_name(name_head(label))
            if said.isascii():
                h_tokens = _name_tokens(head_folded)
                span = len(q_tokens)
                if span <= len(h_tokens) and any(h_tokens[i:i + span] == q_tokens for i in range(len(h_tokens) - span + 1)):
                    sub_hits[place["id"]] = place
                    break
            elif q_compact in head_folded.replace(" ", ""):
                sub_hits[place["id"]] = place
                break
    return next(iter(sub_hits.values())) if len(sub_hits) == 1 else None


def _trip_region(plan: dict | None) -> list[tuple[float, float]]:
    return [tuple(place["coords"]) for place in (plan or {}).get("places", []) if place.get("coords")]


def _trip_viewbox(plan: dict | None) -> tuple[float, float, float, float] | None:
    """Nominatim viewbox `(left_lon, top_lat, right_lon, bottom_lat)` around the trip's stored coordinates,
    padded by ~55 km so geocoding prefers the trip's region without excluding distant places."""
    region = _trip_region(plan)
    if not region:
        return None
    lats = [lat for lat, _ in region]
    lons = [lon for _, lon in region]
    if max(lons) - min(lons) > 180:
        return None
    mid_lat = (min(lats) + max(lats)) / 2
    lat_pad = 0.5
    lon_pad = 0.5 / max(0.2, math.cos(math.radians(mid_lat)))
    left = round(max(-180.0, min(lons) - lon_pad), 2)
    right = round(min(180.0, max(lons) + lon_pad), 2)
    bottom = round(max(-90.0, min(lats) - lat_pad), 2)
    top = round(min(90.0, max(lats) + lat_pad), 2)
    return (left, top, right, bottom)


def location_of(place: dict) -> str:
    return place["transit_id"] if place.get("transit_id") else ",".join(str(coordinate) for coordinate in place["coords"])


def place_location(plan: dict | None, value: str) -> str:
    """Where to look up a lookup's end: a trip place's stop or coordinates (by ID or name), else the text as sent."""
    place = match_place(plan, value)
    return location_of(place) if place else value


# A name the trip does not store, resolved this far from every place of the trip, is refused (A11): Wien Hbf lies 211 km
# from a Salzkammergut trip; the replay's Hannover Ahlem lies over 500 km from every place of its trip.
FAR_KM = 300


def coordinates(plan: dict | None, value: str) -> tuple[float, float] | None:
    place = match_place(plan, value)
    if place and place.get("coords"):
        return tuple(place["coords"])
    found = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*", value)
    return (float(found[1]), float(found[2])) if found else None


def kilometres(first: tuple[float, float], second: tuple[float, float]) -> float:
    latitude = math.radians(second[0] - first[0])
    longitude = math.radians(second[1] - first[1])
    haversine = math.sin(latitude / 2) ** 2 + math.cos(math.radians(first[0])) * math.cos(math.radians(second[0])) * math.sin(longitude / 2) ** 2
    return 6371 * 2 * math.asin(min(1, math.sqrt(haversine)))


def place_row(place: dict, here: tuple[float, float] | None, local: datetime, language: str) -> dict:
    """A place of the trip at a moment: whether its stored hours have it open at `local`, when it closes, where the
    hours were read, and how far it is from `here` (None without a point)."""
    distance = kilometres(here, tuple(place["coords"])) if here and place.get("coords") else None
    is_open, closes = opening_at(place.get("opening_hours") or [], local.weekday(), local.hour * 60 + local.minute)
    row = dict(id=place["id"], name=place["name"], name_local=place["name_local"], kind=place.get("kind"),
               distance_km=round(distance, 2) if distance is not None else None, open=is_open,
               opening_hours=place.get("opening_hours") or [], hours_source=place.get("hours_source"))
    if closes is not None:
        row["closes"] = f"{closes % 1440 // 60:02d}:{closes % 60:02d}" + (("（次日）" if language == "zh" else " (next day)") if closes > 1440 else "")
    if is_open is None and place.get("hours"):
        row["hours"] = place["hours"]
    return row


def place_rows(plan: dict | None, here: tuple[float, float], local: datetime, reach: float, words: list[str],
               language: str) -> list[dict]:
    """The trip's places within `reach` km of `here`, nearest first (place_row each): open_places (A7) and turn's
    points (A12). `words` filter by the name, kind or notes."""
    rows = []
    for place in (plan or {}).get("places", []):
        said = " ".join(str(place.get(key) or "") for key in ("name", "name_local", "kind", "notes")).casefold()
        if not place.get("coords") or any(word not in said for word in words):
            continue
        row = place_row(place, here, local, language)
        if row["distance_km"] <= reach:
            rows.append(row)
    return sorted(rows, key=lambda row: row["distance_km"])


RAIL = {"rail", "train", "regional_rail", "highspeed_rail", "long_distance", "night_rail", "regional_fast_rail", "suburban"}
STATION_KINDS = {"station", "train_station", "railway_station", "rail_station"}
NEAR_KM = 3.0  # a planned train "goes to" the lookup's destination when it ends this close to it
TRANSFER = timedelta(minutes=3)  # from the feeder's arrival at the station to the train's departure


def stations(plan: dict | None, origin: str, destination: str) -> list[dict]:
    """The trip's stations a train toward the destination leaves from (A7): the origins of the plan's rail travel
    blocks that end at or near the destination; without such a block, places of a station kind. At most two."""
    places = {place["id"]: place for place in (plan or {}).get("places", [])}
    goal = coordinates(plan, destination)
    start = match_place(plan, origin)
    found = []
    for day in (plan or {}).get("days", []):
        for option in day.get("plans", []):
            for track in option.get("tracks", []):
                blocks = track.get("blocks", [])
                for position, block in enumerate(blocks):
                    if block.get("kind") != "travel" or str(block.get("mode") or "").casefold() not in RAIL:
                        continue
                    source = block.get("origin") or (blocks[position - 1].get("place") if position else None)
                    end = places.get(block.get("destination") or block.get("place"))
                    reaches = end is not None and ((match_place(plan, destination) or {}).get("id") == end["id"] or (
                        goal is not None and end.get("coords") and kilometres(goal, tuple(end["coords"])) <= NEAR_KM))
                    if source in places and reaches:
                        found.append(places[source])
    if not found:
        found = [place for place in places.values() if str(place.get("kind", "")).casefold() in STATION_KINDS]
    usable = [place for place in found if (place.get("transit_id") or place.get("coords")) and place["id"] != (start or {}).get("id")]
    return list({place["id"]: place for place in usable}.values())[:2]


def by_ride(itinerary: Itinerary) -> bool:
    return any(leg.mode != "walk" for leg in itinerary.legs)


def by_rail(itinerary: Itinerary) -> bool:
    return any(leg.mode in RAIL for leg in itinerary.legs)


def arrives_by_rail(itinerary: Itinerary) -> bool:
    """The ride that reaches the destination is a train (A10 replay: a route of U6, S1, then the VAB 5 bus was called the
    last train because one ride was rail)."""
    rides = [leg for leg in itinerary.legs if leg.mode != "walk"]
    return bool(rides) and rides[-1].mode in RAIL


def train_ride(view: dict) -> dict:
    """The train a “last train” names: the ride that reaches the destination (arrives_by_rail), its own time and line,
    never the first ride's (A11 replay: “火车最后一班 00:47 18” named the tram to the station of the 00:53 REX)."""
    return [leg for leg in view["legs"] if not leg["walk"]][-1]


def line_key(line: str | None) -> tuple[str, str]:
    """A line as letters and digits apart: “RJX 19959” → ("rjx", "19959")."""
    bare = re.sub(r"\s+", "", (line or "").casefold())
    return re.sub(r"\d", "", bare), re.sub(r"\D", "", bare)


def plan_rides(plan: dict | None, destination: str, found: list[Itinerary], start: datetime, until: datetime, tz: ZoneInfo,
               language: str, app: str | None, closes: datetime | None = None, origin: str | None = None) -> list[dict]:
    """The plan's own trains to this destination (boarding nodes with a line) that leave inside the searched span, and
    whether this lookup found each (a12b replay: the 22:42 RJX was among the departures, the compact result did not show
    it, and the answer said “这次没查到，以下面的班次为准”). A ride at that minute with the same line, or the same kind of
    train under another number (“时刻表里叫 …”), is found, with the whole way from the origin (way_sentence: when to
    set off, every ride with its direction, where to get off and change, the arrival; 11-04 quality judge: “走到 Wien
    Brigittaplatz 坐 22:16 的 5B” named no stop to get off, and answers wrote “5B 到 Hauptbahnhof”, where 5B never
    goes); else the sentence says the timetable data did not have it and where to check it, never that it is gone.
    S4h2: when the plan stores its own way from `origin` to that train (the first part's “计划里是 21:45 … 出门”),
    leaving at another time than the one found, the sentence says whether a connection leaving then is in these results
    too (`way`), so the two parts do not give two ways unexplained; its time is the stored one, marked so."""
    said, place = LAST_SAY.get(language, LAST_SAY["en"]), match_place(plan, destination)
    told = []
    for day, anchor, instant in anchors(plan):
        if not place or not anchor.get("line") or anchor.get("destination") != place["id"] or instant is None or not start <= instant <= until:
            continue
        want = line_key(anchor["line"])
        rides = [(itinerary, leg) for itinerary in found for leg in itinerary.legs if leg.mode != "walk"
                 and abs((leg.depart - instant).total_seconds()) < 60
                 and any(part and part == other for part, other in zip(want, line_key(leg.line)))]
        exact = [(itinerary, leg) for itinerary, leg in rides if line_key(leg.line) == want]
        match = max(exact or rides, key=lambda pair: pair[0].depart, default=None)
        time = views.clock(instant, tz)
        if match is None:
            named = (app or said["app"]) + (" " if language == "zh" and (app or said["app"])[-1].isascii() else "")
            sentence = said["plan_missing"].format(time=time, line=anchor["line"], app=named)
        else:
            itinerary, leg = match
            leave = way_sentence(views.connection_view(itinerary, tz, language), language, closes, tz, app or said["app"])
            sentence = said["plan_found" if line_key(leg.line) == want else "plan_found_as"].format(
                time=time, line=anchor["line"], found=leg.line, leave=leave)
        way = planned_leave(plan, day, anchor, origin, tz) if match is not None else None
        kept = None
        if way is not None and start <= way and abs(way - match[0].depart) > WAY_SLACK:
            kept = min((itinerary for itinerary, _ in rides if abs(itinerary.depart - way) <= WAY_SLACK),
                       key=lambda itinerary: abs(itinerary.depart - way), default=None)
            sentence += said["plan_way" if kept else "plan_way_missing"].format(leave=views.clock(way, tz))
        told.append(dict(anchor_id=anchor["id"], time=time, line=anchor["line"], found=match is not None,
                         found_line=match[1].line if match else None, sentence=sentence, itinerary=match[0] if match else None,
                         way=kept))
    return told


WAY_SLACK = timedelta(minutes=5)  # S4h2: a connection leaving this close to the plan's own time to leave is the plan's way


def planned_leave(plan: dict | None, day: str, anchor: dict, origin: str | None, tz: ZoneInfo) -> datetime | None:
    """When the plan has someone set off from `origin` on its own way to a boarding node's stop: the latest start of a
    travel block of the followed plan on `day` from that place to that stop; None when it stores none."""
    start, day = match_place(plan, origin) if origin else None, str(day)
    entry = next((entry for entry in (plan or {}).get("days", []) if str(entry["date"]) == day), None) if start else None
    leaves = [local_instant(day, block["start"], tz.key) for option in (entry or {}).get("plans", [])[:1]
              for track in option.get("tracks", []) for block in track.get("blocks", [])
              if block.get("kind") == "travel" and block.get("origin") == start["id"] and block.get("destination") == anchor.get("place")
              and block.get("start")]
    return max((leave for leave in leaves if leave is not None), default=None)


def cancelled(itinerary: Itinerary) -> bool:
    return any(leg.extra.get("cancelled") for leg in itinerary.legs)


def ticket(view: dict, language: str, stored: bool = False) -> dict:
    """Whether a route needs a ticket of its own, where that can be told from the timetable: a long-distance coach
    always does. Otherwise the trip's stored tickets when it has some (A12: “票价和通票没查” beside a stored 24-hour ticket
    and its €2.30 supplement made the host write “市内票可能不够、查票罚款”), else unknown."""
    coach = [leg for leg in view["legs"] if leg["mode"] == "coach" or "flix" in f"{leg.get('line')} {leg.get('operator')}".casefold()]
    if coach:
        line = coach[0].get("line") or coach[0].get("operator") or "coach"
        return dict(need="extra", why=f"长途大巴 {line} 要单独买票" if language == "zh" else f"the coach {line} needs its own ticket")
    if stored:
        return dict(need="stored", why="按这趟存的票" if language == "zh" else "as the trip's stored tickets say")
    return dict(need="unknown", why="票价和通票没查" if language == "zh" else "fares and passes were not checked")


# --- the trip's stored tickets (A12) ------------------------------------------------------------------------------------------
TICKET_KINDS = ("ticket", "pass")
TICKET_DAYS = 1  # a ticket bought the day before still counts (a 24-hour ticket bought in the afternoon)
# A16 (quality judge 8): the line was the record (“已买：24 Stunden Wien 数字票（10-31 下午起维也纳市内的车（13A、U4、…），盖到
# 去机场火车的市内段）€9.70/人；现场买：…（Wien Hbf → 维也纳机场（市内段由 24 小时票管））€2.30/人（估的），买不到时：…”):
# now one sentence, each ticket with the head of what it covers, a price only for what is still to buy, “约” for an
# estimate, “/人” only when a fare is for more than one person.
TICKET_SAY = {"zh": dict(head="票：", bought="已买", booked="已订", on_site="现场买", to_buy="要买", join="；", instead="，买不到就买",
                         covers="（{segment}）", about="约 ", each="/人", price="，{price}"),
              "en": dict(head="Tickets: ", bought="bought", booked="booked", on_site="to buy on site", to_buy="to buy", join="; ",
                         instead=", if that cannot be bought, ", covers=" ({segment})", about="about ", each=" per person", price=", {price}")}


def price(fare: dict, said: dict) -> str:
    amount = fare.get("amount_per_person")
    if amount is None:
        return ""
    money = f"€{amount:.2f}" if (fare.get("currency") or "EUR") == "EUR" else f"{amount:.2f} {fare['currency']}"
    return said["price"].format(price=(said["about"] if fare.get("estimated") else "") + money + (said["each"] if len(fare.get("subject") or []) > 1 else ""))


def fare_covers(fare: dict) -> str:
    """What a fare covers, as the head of its stored words: no brackets, up to the first comma (“10-31 下午起维也纳市内的车”)."""
    bare = re.sub(r"（[^（）]*）|\([^()]*\)", "", re.sub(r"（[^（）]*）|\([^()]*\)", "", fare.get("segment") or ""))
    return re.split(r"[，,；;：:]", bare)[0].strip()


def stored_tickets(plan: dict | None, day: str, language: str) -> dict | None:
    """The tickets the trip stores for `day` (or bought up to TICKET_DAYS before): each with what it is, its status and
    its fares (ticket, the segment it covers, the price; an estimated price says so). One sentence says them once; no
    stored ticket gives None. `party` is how many people one fare is for at most (a fare for one: no “/人”). The service
    does not judge which ticket a route needs: it says what is stored."""
    from tripwright.render.first_part import spaced

    said = TICKET_SAY.get(language, TICKET_SAY["en"])
    first = Date.fromisoformat(day) - timedelta(days=TICKET_DAYS)
    found = [booking for booking in (plan or {}).get("bookings", []) if str(booking.get("kind", "")).casefold() in TICKET_KINDS
             and booking.get("status") in ("bought", "booked", "on_site", "to_buy")
             and first <= Date.fromisoformat(str(booking["date"])) <= Date.fromisoformat(day)]
    if not found:
        return None
    parts = []
    for booking in found:
        fares = sorted(booking.get("fares") or [], key=lambda fare: bool(fare.get("alternative")))
        paid = booking["status"] in ("bought", "booked")
        if not fares:
            parts.append(spaced(said[booking["status"]], " " if language != "zh" else "", re.split(r"[：:（(]", booking["what"])[0].strip()))
            continue
        told = []
        for fare in fares:
            head = fare_covers(fare) if not fare.get("alternative") else ""
            named = fare["ticket"] + (said["covers"].format(segment=head) if head and head != fare["ticket"] else "")
            told.append(spaced(said["instead"] if fare.get("alternative") else "", named) + ("" if paid else price(fare, said)))
        parts.append(spaced(said[booking["status"]], " " if language != "zh" else "", told[0]) + "".join(told[1:]))
    items = [dict(id=booking["id"], status=booking["status"], what=booking["what"],
                  fares=[{key: fare.get(key) for key in ("ticket", "segment", "amount_per_person", "currency", "estimated", "alternative")}
                         for fare in booking.get("fares") or []]) for booking in found]
    party = max((len(fare.get("subject") or booking.get("subject") or []) for booking in found for fare in booking.get("fares") or []), default=None)
    return dict(text=said["head"] + said["join"].join(parts), items=items, party=party or None)


def anchors(plan: dict | None):
    for day in (plan or {}).get("days", []):
        for anchor in day.get("anchors", []):
            yield day["date"], anchor, local_instant(day["date"], anchor["time"], plan["timezone"])


# --- what a hard node's time means (A10, D-67): read from its fields, in this one table ------------------------------------
# a9b: the anchor “22:42 RJX at Wien Hbf, toward the airport” was read as “be at the airport by 22:42”. A node with a
# vehicle (its `line`, or the `destination` it rides to) and the `place` it leaves from is the moment that vehicle boards
# at `place`; every other node is a time to be at its place, an external deadline, the plan's own target or not marked.
# A11: a node done online (`where: online`, “网上值机截止”) is no time to be anywhere: never a deadline to reach, never a
# latest departure (replay: “要 05:45 前到，最晚 05:13 出门” for the online check-in). Never decided by an anchor's ID.
ANCHOR_MEANINGS = (
    ("online_deadline", "where online: done on a phone or computer wherever the person is; no place to be at, no latest departure",
     lambda anchor: anchor.get("where") == "online"),
    ("boarding_time", "line or destination, with place: the vehicle boards at place at time",
     lambda anchor: bool(anchor.get("place")) and bool(anchor.get("line") or anchor.get("destination"))),
    ("arrival_deadline", "any other node: be at place by time (deadline external, plan or not marked)",
     lambda anchor: True),
)


def anchor_meaning(anchor: dict) -> str:
    """online_deadline, boarding_time or arrival_deadline, from the node's fields by ANCHOR_MEANINGS."""
    return next(meaning for meaning, _, applies in ANCHOR_MEANINGS if applies(anchor))


def place_label(plan: dict | None, place_id: str | None) -> str | None:
    place = next((place for place in (plan or {}).get("places", []) if place["id"] == place_id), None)
    return (place.get("name_local") or place.get("name")) if place else place_id


def anchor_conflict(plan: dict | None, anchor: dict, arguments: dict, instant: datetime, tz: ZoneInfo) -> str | None:
    """Why the host's other arguments contradict what the anchor's fields say (ANCHOR_MEANINGS), with the fix; None
    when they agree. The node sets the target alone: `by` or `board_at` beside it is refused, saying which kind of time
    the node is. A boarding node is caught at its place: the destination is that place or the place the vehicle rides
    to."""
    name, at = anchor["id"], views.clock(instant, tz)
    if anchor_meaning(anchor) == "boarding_time":
        stop, toward = place_label(plan, anchor["place"]), place_label(plan, anchor.get("destination"))
        what = (f"hard node {name!r} is a boarding time: {anchor.get('line') or 'the vehicle'} leaves {stop} at {at}"
                + (f" toward {toward}" if toward else "") + ", not a deadline to be at the destination")
        fix = (f"Send one of anchor_id, by or board_at. To catch it: anchor_id={name!r} alone (the service searches to "
               f"{stop}). For tonight's last connection to {toward or arguments['destination']}: latest_departure with "
               f"origin and destination only.")
    else:
        what = (f"hard node {name!r} is a time to be at {place_label(plan, anchor.get('place')) or 'its place'} by {at} "
                f"({anchor.get('deadline') or 'not marked'}), not a vehicle's boarding time")
        fix = (f"Send one of anchor_id, by or board_at: anchor_id={name!r} alone for this node, by alone for another "
               f"arrival deadline, board_at alone (destination the boarding stop) to catch a vehicle.")
    for key, kind in (("by", "an arrival deadline"), ("board_at", "a boarding time")):
        if arguments.get(key):
            return f"{what}; arguments.{key} ({kind}) was sent with it. {fix}"
    if anchor_meaning(anchor) == "boarding_time":
        said = (match_place(plan, arguments["destination"]) or {}).get("id", arguments["destination"])
        if said not in {anchor["place"], anchor.get("destination")} - {None}:
            return f"{what}; arguments.destination {arguments['destination']!r} is neither {stop} nor {toward or 'its destination'}. {fix}"
    return None


def deadline_target(plan: dict | None, arguments: dict, tz: ZoneInfo) -> dict:
    """What the departure must reach: the plan's target (`plan_by`: the time less the plan's buffer) and the limit
    (`limit`: an external deadline; for a target not marked, its own time; for a plan target, the external deadline
    behind it, if one is known). An anchor's meaning comes from ANCHOR_MEANINGS: a boarding node is reached by being at
    its place (`board_place`) by its time, as with `board_at`; `meaning` says which (A10)."""
    anchor, board_place = None, None
    if arguments.get("anchor_id"):
        found = [(day, entry, instant) for day, entry, instant in anchors(plan)
                 if entry["id"] == arguments["anchor_id"] and arguments.get("date") in (None, day)]
        if not found:
            raise ValueError(f"Invalid query arguments: arguments.anchor_id: no hard node {arguments['anchor_id']!r} in the "
                             f"current plan" + (f" on {arguments['date']}" if arguments.get("date") else ""))
        if len(found) > 1:
            raise ValueError(f"Invalid query arguments: arguments.anchor_id: {arguments['anchor_id']!r} is on several days; add arguments.date")
        day, anchor, instant = found[0]
        if instant is None:
            raise ValueError("The hard node's local time is ambiguous or does not exist on that day")
        if anchor_meaning(anchor) == "online_deadline":
            raise ValueError(f"Invalid query arguments: hard node {anchor['id']!r} is done online (where: online) by "
                             f"{views.clock(instant, tz)}: nobody has to be anywhere then, so it has no latest departure. "
                             f"For tonight's last connection send origin and destination only; for a time to be there, "
                             f"that node's anchor_id or by.")
        conflict = anchor_conflict(plan, anchor, arguments, instant, tz)
        if conflict:
            raise ValueError("Invalid query arguments: " + conflict)
        if anchor_meaning(anchor) == "boarding_time":
            deadline, board_place = "board", anchor["place"]
        else:
            deadline = anchor.get("deadline") or "unmarked"
        buffer, text = anchor.get("buffer_minutes", 0), anchor.get("text")
    else:
        if arguments.get("board_at"):
            # A boarding time AT the destination stop (A9): the target is being at that stop then, not reaching a
            # final destination; it never reads as an arrival deadline.
            instant = moment(arguments["board_at"], arguments.get("date"), tz, "board_at")
            day, deadline, buffer, text = instant.astimezone(tz).date().isoformat(), "board", 0, None
        else:
            instant = moment(arguments["by"], arguments.get("date"), tz, "by")
            day, deadline, buffer, text = instant.astimezone(tz).date().isoformat(), arguments.get("deadline") or "unmarked", 0, None
    limit, limit_from = (instant, "target") if deadline != "plan" else external_after(plan, arguments, instant, anchor, tz)
    return dict(anchor_id=arguments.get("anchor_id"), date=day, text=text, deadline=deadline, buffer_minutes=buffer,
                meaning="boarding_time" if deadline == "board" else "arrival_deadline",
                at=instant, plan_by=instant - timedelta(minutes=buffer), limit=limit, limit_from=limit_from,
                board_place=board_place, line=(anchor or {}).get("line"), toward=(anchor or {}).get("destination"))


def external_after(plan, arguments, instant, anchor, tz) -> tuple[datetime | None, str | None]:
    given = arguments.get("external_deadline")
    if given:
        linked = next((found for _, entry, found in anchors(plan) if entry["id"] == given), None)
        limit = linked or moment(given, arguments.get("date"), tz, "external_deadline")
        if limit <= instant:
            raise ValueError("Invalid query arguments: arguments.external_deadline must come after the plan target")
        return limit, given if linked else "argument"
    if anchor is None:
        return None, None
    later = [(found, entry) for _, entry, found in anchors(plan) if entry.get("deadline") == "external" and found is not None
             and instant < found <= instant + timedelta(hours=LINK_HOURS) and anchor_meaning(entry) != "online_deadline"]
    place = anchor.get("place")
    later = [pair for pair in later if pair[1].get("place") == place] or ([] if place else later) or \
        [pair for pair in later if not pair[1].get("place")]
    if not later:
        return None, None
    found, entry = min(later, key=lambda pair: pair[0])
    return found, entry["id"]


def ride_text(view: dict, language: str) -> str:
    """Every ride of a connection in order, each with its own line, from and to stop and times (A8: the first ride's
    line with the last ride's stop read as a direct ride)."""
    rides = [leg for leg in named_lines(view, language)["legs"] if not leg["walk"]]
    if not rides:
        return views.leg_line(view["legs"][0], language)
    return views.words(language)["then"].join(views.leg_line(leg, language) for leg in rides)


# --- sentences a host copies (A8, D-57, D-60) ---------------------------------------------------------------------------
# A Transitous feed list (coverage.files_for) -> the regions.yaml row whose timetable app the check sentence names.
FEED_REGIONS = {"at": "at-rural", "ch": "ch", "de": "de"}
SAY = {"zh": dict(target="要 {plan_by} 前到，最晚 ", partial="要 {plan_by} 前到，可以坐：", after="误了 {board} 那班，之后还有 {count} 班赶得上 {bound}；最早的：",
                  none_after="误了 {board} 那班，之后没有赶得上 {bound} 的班次{basis}",
                  miss="要是误了 {board} 那班，就赶不上 {plan_by}{basis}", unknown_after="误了 {board} 那班之后还有没有赶得上的，没查到",
                  last="赶得上 {bound} 的最后一班是 {board} {line}（{leave}）", last_rides="赶得上 {bound} 的最后一班是 {board} 出发{rides}（{leave}）",
                  next="；再下一班 {board} 开，{reach} 到，过了 {bound}",
                  basis="{basis}", none_reach="要 {plan_by} 前到，查到的班次都赶不上{basis}",
                  only_limit="要是 {limit} 前到也行，还能坐：", reached="查到 {reached} 为止；之后的没查",
                  empty="{start} 起没查到班次；不能说没车，也不能说“最后一班”"),
       "en": dict(target="To arrive by {plan_by}, at the latest: ", partial="To arrive by {plan_by}, you can take: ", after="If you miss the {board}, {count} more arrive by {bound}; the first: ",
                  none_after="If you miss the {board}, nothing after it arrives by {bound}{basis}",
                  miss="If you miss the {board}, you will not make {plan_by}{basis}", unknown_after="Whether anything after the {board} arrives in time was not found",
                  last="The last one that arrives by {bound} is the {board} {line} ({leave})",
                  last_rides="The last one that arrives by {bound} starts at {board}{rides} ({leave})",
                  next="; the next leaves {board} and arrives {reach}, after {bound}",
                  basis="{basis}", none_reach="To arrive by {plan_by}: none of the connections found makes it{basis}",
                  only_limit="If {limit} is late enough: ", reached="Searched up to {reached}; nothing after it was searched",
                  empty="No departures found from {start}: do not say there is none, or \"the last one\""),
       }


def searched(meta: dict) -> dict:
    """The stops the transit provider searched from and to, as it took them: what was typed, the stop's name and ID,
    how it was chosen, the other matches (A8: a typed name is not taken to mean its first match unseen)."""
    return {end: {key: meta[end].get(key) for key in ("said", "name", "stop_id", "how", "alternatives") if meta[end].get(key)}
            for end in ("origin", "destination") if meta.get(end)}


def end_name(plan: dict | None, said: str, searched: dict | None) -> str | None:
    """The name to type for an end: the trip's place's local name, else the stop the provider searched, else what was
    typed unless it is coordinates or a stop ID."""
    place = match_place(plan, said)
    if place:
        return place.get("name_local") or place.get("name")
    if searched and searched.get("name"):
        return searched["name"]
    return None if re.fullmatch(r"\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*", said) or (re.search(r"[:_]", said) and " " not in said) else said


def arrival_name(plan: dict | None, said: str, searched: dict | None, view: dict | None, language: str) -> str:
    """The destination's name in a sentence: end_name, else the stop where `view` gets off, else “终点” (a11b: a
    destination given as coordinates, with no stored place, read “夜里一直有车到 None”)."""
    return end_name(plan, said, searched) or ((view or {}).get("alights") or {}).get("stop") or \
        ("终点" if language == "zh" else "the destination")


def feed_region(files: set[str]) -> str | None:
    return next((FEED_REGIONS[name] for name in sorted(files) if name in FEED_REGIONS), None)


HOW = {"zh": dict(real="实时晚点", platform="站台", disruption="临时停运", join="、", last="和",
                  missing="{what}时刻表里没有，出发前在 {app}查。搜 {query}{when}。{steps}结果里看实时时刻、站台和停运通知。",
                  when="，出发时间填 {clock}", not_yet="这段日期的班次还没进数据，在 {app}查。搜 {query}{when}。{steps}",
                  missed="误了主选，查末班：在 {app}搜 {query}，出发时间填 {clock}。"),
       "en": dict(real="real-time delays", platform="platforms", disruption="disruptions", join=", ", last=" and ",
                  missing="The timetable does not have {what}; check them in {app} before you leave. Search {query}{when}. {steps} "
                          "The results show real-time times, platforms and disruption notices.",
                  when=", departure time {clock}", not_yet="This date's services are not in the data yet; check them in {app}. "
                                                         "Search {query}{when}. {steps}",
                  missed="If you miss the first choice, check the last one: in {app} search {query}, departure time {clock}.")}


def listed(items: list[str], said: dict) -> str:
    return items[0] if len(items) == 1 else said["join"].join(items[:-1]) + said["last"] + items[-1]


def how_to_check(view: dict | None, ends: tuple[str | None, str | None], region: str | None, notes: list[dict],
                 language: str, reports: list[dict] = ()) -> dict | None:
    """Where to get what this lookup cannot give (D-61), for the end of the answer, not each transit line: real-time
    delays where the rides are timetable only, platforms the data lacks, and disruptions always; for a date the data
    does not reach yet, that day's services. The app is the region's timetable tool (regions.yaml), with what to type,
    the steps and a link; this trip's or the user's long-term app setting (`reports`, from consider.sources) comes
    first (M1). `view` is the connection the answer takes (its first ride's stop → its last ride's stop); without one,
    `ends` are the names to search."""
    from tripwright.render import lines
    from tripwright.render.regions import choose

    said = HOW.get(language, HOW["en"])
    rides = [leg for leg in (view or {}).get("legs", []) if not leg["walk"]]
    origin, destination = (rides[0]["from"], rides[-1]["to"]) if rides else ends
    if not origin or not destination or origin == destination:
        return None
    tool = choose(region, reports=reports).timetable
    leg = lines.transit_leg("", origin, destination, mode="bus", region=region, language=language, reports=reports,
                            day=rides[0]["depart_at"][:10] if rides else None, clock=rides[0]["depart"] if rides else None)
    when = said["when"].format(clock=rides[0]["depart"]) if rides else ""
    app = leg["search"]["app"]
    named = app + (" " if language == "zh" and app[-1].isascii() else "")  # "ÖBB App 查", "Google 地图查"
    steps = tool.usage(language)
    steps = steps[0].upper() + steps[1:] if language == "en" else steps
    if not rides and any(note["kind"] in ("not_yet", "too_old") for note in notes):
        what, text = ["not_yet"], said["not_yet"].format(app=named, query=leg["search"]["query"], when=when, steps=steps)
    elif not rides:
        return None
    else:
        what = (["real_time"] if not all(ride.get("real_time") for ride in rides) else []) + \
            (["platform"] if not all(ride.get("platform") for ride in rides) else []) + ["disruption"]
        names = [said[{"real_time": "real", "platform": "platform", "disruption": "disruption"}[item]] for item in what]
        text = said["missing"].format(what=listed(names, said), app=named, query=leg["search"]["query"], when=when, steps=steps)
    return dict(what=what, app=app, search=leg["search"]["query"], clock=rides[0]["depart"] if rides else None,
                steps=tool.usage(language), link=leg["link"], text=text)


def trip_sources(store: Store, owner: str, plan: dict | None, region: str | None, language: str) -> tuple[list[dict], dict]:
    """This trip's app choices for the lookup's region (render.regions.choose reports) and the one-line offer to draft
    a question, in English and the region's languages (M1; D-61 four, six)."""
    from tripwright import consider

    known = consider.sources(store, owner, plan, at=now(), language=language, region=region)
    offer = consider.offer(known["languages"], language)
    return known["reports"], dict(say=offer["say"], languages=offer["languages"])


def head_sentences(meta: dict, notes: list[dict], language: str) -> list[str]:
    """What the user must see before the times: a stop searched under another name than typed, and coverage limits."""
    found = [views.resolved_sentence(end, meta.get(end), language) for end in ("origin", "destination")]
    return [text for text in found if text] + [note["text"] for note in notes]


def latest_sentences(result: dict, target: dict, connections: list[Itinerary], start: datetime, tz: ZoneInfo, language: str,
                     stop: str | None = None, closes: datetime | None = None) -> list[str]:
    """latest_departure as sentences a host copies: the first choice, what is left after it (how many, the first),
    the last one that still arrives in time with the next one, or how far the search reached. A boarding target says
    where the vehicle is caught (`stop`; A10: “要 22:42 前到” read as reaching the airport by then)."""
    said = SAY.get(language, SAY["en"])
    if target["meaning"] == "boarding_time":
        line = target.get("line")
        caught = (f"赶 {{plan_by}} 在 {stop or '上车站'} 开的" + (f" {line}，" if line else "车，") if language == "zh"
                  else f"To catch the {{plan_by}} {line or 'service'} at {stop or 'the boarding stop'}, ")
        said = dict(said, target=caught + ("最晚 " if language == "zh" else "at the latest: "),
                    partial=caught + ("可以坐：" if language == "zh" else "you can take: "),
                    none_reach=caught + ("查到的班次都赶不上{basis}" if language == "zh" else "none of the connections found makes it{basis}"))
    plan_by, limit = views.clock(target["plan_by"], tz), views.clock(target["limit"], tz) if target["limit"] else None
    bound_at = target["limit"] or target["plan_by"]
    bound = views.clock(bound_at, tz)
    covered, primary, fallback = result["window"]["covers_target"], result["primary"], result["fallback"]

    def told(view):
        return connection_sentence(view, language, closes, tz)

    def kind(view):
        """The per-connection real-time suffix: empty when every ride is timetable-only (the result's `note` says that
        once, A9) so the answer never carries “按时刻表，不是实时” on each line."""
        return views.basis_suffix([leg for leg in view["legs"] if not leg["walk"]], language)

    out = []
    usable = sorted((itinerary for itinerary in connections if not cancelled(itinerary)), key=lambda itinerary: itinerary.depart)
    if primary:
        # "at the latest" only when the search went on until connections miss the target; else just one that makes it
        out.append(said["target" if covered else "partial"].format(plan_by=plan_by) + told(primary))
        board = (primary["boards"] or {}).get("time") or primary["leave"]
        after = [itinerary for itinerary in usable if itinerary.depart > aware(primary["leave_at"]) and itinerary.arrive <= bound_at]
        if fallback:
            out.append(said["after"].format(board=board, count=len(after), bound=bound) + told(fallback))
        elif covered and target["limit"] is not None:
            out.append(said["none_after"].format(board=board, bound=bound, basis=kind(primary)))
        elif covered:
            out.append(said["miss"].format(board=board, plan_by=plan_by, basis=kind(primary)))
        else:
            out.append(said["unknown_after"].format(board=board))
    elif result["later"]:
        out.append(said["only_limit"].format(limit=limit) + told(result["later"][0]))
    elif covered and connections:
        out.append(said["none_reach"].format(plan_by=plan_by, basis=""))
    in_time = [itinerary for itinerary in usable if itinerary.arrive <= bound_at]
    if covered and in_time:
        last = views.connection_view(max(in_time, key=lambda itinerary: itinerary.depart), tz, language)
        following = next((itinerary for itinerary in usable if itinerary.depart > aware(last["leave_at"])), None)
        # fix2b: a connection with changes is never named by its first ride (“最后一班是 23:03 D”: the tram to the train)
        rides = boarded_rides(last, language)
        text = said["last_rides" if rides else "last"].format(bound=bound, board=(last["boards"] or {}).get("time") or last["leave"],
                                                              line=(last["boards"] or {}).get("line") or "", rides=rides,
                                                              leave=leave_words(last, closes, tz, language)).replace("  ", " ").replace(" （", "（")
        if following is not None:
            nxt = views.connection_view(following, tz, language)
            text += said["next"].format(board=(nxt["boards"] or {}).get("time") or nxt["leave"], reach=nxt["reach"], bound=bound)
        out.append(text + kind(last))
    elif not connections:
        out.append(said["empty"].format(start=views.clock(start, tz)))
    elif not covered:
        out.append(said["reached"].format(reached=views.clock(max(itinerary.depart for itinerary in connections), tz)))
    return out


def departure_rows(itineraries: list[Itinerary], tz: ZoneInfo, bound: datetime) -> list[dict]:
    """Every connection a latest_departure search found, slim, for the answer check: when it leaves, its rides, when it
    arrives, whether it is in time."""
    rows = []
    for itinerary in sorted(itineraries, key=lambda itinerary: itinerary.depart):
        rides = [leg for leg in itinerary.legs if leg.mode != "walk"]
        rows.append(dict(leave=views.clock(itinerary.depart, tz), reach=views.clock(itinerary.arrive, tz),
                         rides=[dict(line=leg.line, depart=views.clock(leg.depart, tz), arrive=views.clock(leg.arrive, tz),
                                     **{"from": leg.origin, "to": leg.destination}) for leg in rides],
                         cancelled=cancelled(itinerary), in_time=itinerary.arrive <= bound))
    return rows


def latest_summary(result: dict, tz: ZoneInfo, language: str) -> str:
    target, said = result["target"], DEADLINE_WORDS.get(language, DEADLINE_WORDS["en"])
    plan_by, limit, buffer = target["plan_by"], target["limit"], target["buffer_minutes"]
    if language == "zh":
        named = (f"{target['text'] or '目标'} {target['time']}（{said[target['deadline']]}"
                 + (f"，计划留 {buffer} 分钟，按 {plan_by} 到算" if buffer else "") + "）")
    else:
        named = (f"{target['text'] or 'target'} {target['time']} ({said[target['deadline']]}"
                 + (f", the plan keeps {buffer} min, so by {plan_by}" if buffer else "") + ")")
    primary, later, fallback = result["primary"], result["later"], result["fallback"]
    if language == "zh":
        parts = [f"{named}：最晚 {primary['leave']} 出门，{ride_text(primary, language)}" if primary
                 else f"{named}：窗口里没有赶得上的班次"]
        if later:
            parts.append(f"只按外部截止 {limit} 还能坐 " + "、".join(ride_text(view, language) for view in later) + "（过了计划目标）")
        parts.append(f"误了主选的后备：{ride_text(fallback, language)}" if fallback else result["fallback_note"])
        others = [entry for entry in result.get("candidates", []) if "first_choice" not in entry["route"]]
        if others:
            parts.append("别的走法：" + "、".join(
                f"{entry['label']}最晚 {entry['leave']} 出门，{entry['reach']} 到" + ("（过了计划目标）" if entry["past_plan_target"] else "")
                + ("，" + entry["ticket"]["why"] if entry["ticket"]["need"] == "extra" else "") for entry in others))
        if not result["window"]["covers_target"]:
            parts.append(result["window"]["text"])
        return "；".join(part for part in parts if part)
    parts = [f"{named}: leave by {primary['leave']}, {ride_text(primary, language)}" if primary
             else f"{named}: no connection in the window"]
    if later:
        parts.append(f"by the external deadline {limit} only: " + ", ".join(ride_text(view, language) for view in later) + " (past the plan target)")
    parts.append(f"if the first choice is missed: {ride_text(fallback, language)}" if fallback else result["fallback_note"])
    others = [entry for entry in result.get("candidates", []) if "first_choice" not in entry["route"]]
    if others:
        parts.append("other routes: " + ", ".join(f"{entry['label']}: leave by {entry['leave']}, arrive {entry['reach']}"
                                                  + (" (past the plan target)" if entry["past_plan_target"] else "") for entry in others))
    if not result["window"]["covers_target"]:
        parts.append(result["window"]["text"])
    return "; ".join(part for part in parts if part)


def covers(itineraries: list[Itinerary], bound: datetime, start: datetime) -> bool:
    """Whether the results reach past the limit: a connection leaving after the last one that arrives in time arrives
    too late, or one leaves at the limit or later. Until then a later departure may still arrive in time."""
    usable = [itinerary for itinerary in itineraries if not any(leg.extra.get("cancelled") for leg in itinerary.legs)]
    last_ok = max((itinerary.depart for itinerary in usable if itinerary.arrive <= bound), default=start)
    return any(itinerary.depart > last_ok and itinerary.arrive > bound for itinerary in usable) or \
        any(itinerary.depart >= bound for itinerary in usable)


def latest_choice(itineraries: list[Itinerary], target: dict, start: datetime, tz: ZoneInfo, language: str) -> dict:
    """The latest connection that reaches the plan's target, the later ones only the external limit allows (marked
    past the plan target), the fallback when the first choice is missed (later than it, within the limit, or none
    with the reason) and whether the search window reaches the limit."""
    plan_by, limit = target["plan_by"], target["limit"]
    bound = limit or plan_by
    usable = sorted((itinerary for itinerary in itineraries if not any(leg.extra.get("cancelled") for leg in itinerary.legs)),
                    key=lambda itinerary: (itinerary.depart, itinerary.arrive))
    primary = max((itinerary for itinerary in usable if itinerary.arrive <= plan_by),
                  key=lambda itinerary: (itinerary.depart, -itinerary.arrive.timestamp()), default=None)
    later = [itinerary for itinerary in usable if limit is not None and plan_by < itinerary.arrive <= limit]
    fallback = next((itinerary for itinerary in usable if primary is not None and itinerary.depart > primary.depart
                     and itinerary.arrive <= bound), None)
    covered = covers(itineraries, bound, start)
    span = views.window(itineraries, tz, start=start, language=language)
    if covered:
        text = (f"查了 {views.clock(start, tz)} 起出发的班次，查到赶不上 {views.clock(bound, tz)} 的为止" if language == "zh"
                else f"Searched departures from {views.clock(start, tz)} until connections miss {views.clock(bound, tz)}")
    elif not itineraries:
        text = (f"{views.clock(start, tz)} 起没查到班次：不能说没有车，也不能说“最后一班”" if language == "zh"
                else f"No departures found from {views.clock(start, tz)}: do not say there is none or \"the last one\"")
    else:
        reached = views.clock(max(itinerary.depart for itinerary in itineraries), tz) if itineraries else views.clock(start, tz)
        text = (f"窗口只到 {reached}：之后出发的班次没查到，不能说“最后一班”" if language == "zh"
                else f"The window only reaches {reached}: later departures were not found, so do not say \"the last one\"")
    if fallback is not None:
        note = None
    elif primary is None:
        note = "没有主选，也就没有后备" if language == "zh" else "No first choice, so no fallback"
    elif limit is None:
        note = ("计划目标后面没标外部截止：误了主选就赶不上计划目标，更晚的班次没列" if language == "zh"
                else "No external deadline is marked after the plan target: missing the first choice misses the target")
    elif not covered:
        note = "主选之后还有没有班次不知道（见窗口）" if language == "zh" else "Whether anything runs after the first choice is unknown (see the window)"
    else:
        note = (f"主选之后到 {views.clock(bound, tz)} 前没有别的班次赶得上" if language == "zh"
                else f"Nothing after the first choice arrives by {views.clock(bound, tz)}")

    def view(itinerary):
        shown = views.connection_view(itinerary, tz, language)
        shown.update(reaches_plan_target=itinerary.arrive <= plan_by, past_plan_target=itinerary.arrive > plan_by,
                     within_limit=itinerary.arrive <= bound)
        return shown

    return dict(primary=view(primary) if primary else None, later=[view(itinerary) for itinerary in later],
                fallback=view(fallback) if fallback else None, fallback_note=note,
                window=dict(span, by="departure", covers_target=covered, target=views.stamp(bound, tz), text=text),
                connections=[view(itinerary) for itinerary in sorted(itineraries, key=lambda itinerary: itinerary.depart)])


TOLD = 3  # connections a transit result writes as sentences
LEG_KEYS = ("mode", "walk", "line", "from", "to", "depart", "arrive", "minutes")
CONNECTION_KEYS = ("leave", "reach", "minutes", "rides", "walk_minutes", "boards", "alights", "cancelled", "past_plan_target")
LATER_SHOWN = 3


def compact_connection(view: dict | None) -> dict | None:
    """A connection without its ISO times, its one-line summary (the legs say the same) and empty leg fields."""
    if view is None:
        return None
    shown = {key: view[key] for key in CONNECTION_KEYS if key in view}
    for end in ("boards", "alights"):
        if shown.get(end):
            shown[end] = {key: shown[end][key] for key in ("stop", "time", "line")}
    shown["legs"] = [{key: leg[key] for key in LEG_KEYS if leg.get(key) not in (None, "")} | ({"cancelled": True} if leg.get("cancelled") else {})
                     for leg in view["legs"]]
    return shown


def compact_candidate(entry: dict) -> dict:
    """A route to compare or a later departure, compact: when to leave, arrive, the ticket and its rides (the first
    choice's walking legs are in `primary`; `detail="full"` has every leg of every route)."""
    shown = {key: entry[key] for key in ("route", "label", "via", "leave", "reach", "minutes", "past_plan_target", "ticket", "boards",
                                         "alights") if key in entry}
    for end in ("boards", "alights"):
        if shown.get(end):
            shown[end] = {key: shown[end][key] for key in ("stop", "time", "line")}
    shown["rides"] = [{key: leg[key] for key in ("mode", "line", "from", "to", "depart", "arrive") if leg.get(key) not in (None, "")}
                      for leg in entry["legs"] if not leg["walk"]]
    shown["walk_minutes"] = entry.get("walk_minutes")
    return shown


def compact_latest(result: dict) -> dict:
    """What an answer needs from latest_departure (A6): v2d measured 85—87 KB from a street address, above what a host
    takes inline. The first choice, the fallback, the first later ones, the window and the summary; `detail="full"` and
    the evidence record keep the rest."""
    evidence = result["evidence"]
    shown = {key: result[key] for key in ("status", "kind", "timezone", "target", "fallback_note", "window", "summary", "reason",
                                          "sentences", "coverage", "offer", "note", "tickets") if key in result}
    # where to check what the timetable lacks: its text already names the app, the search and the steps
    if result.get("how_to_check"):
        shown["how_to_check"] = {key: result["how_to_check"][key] for key in ("what", "text", "link")}
    shown.update(candidates=[compact_candidate(entry) for entry in result.get("candidates", [])], resolved=result.get("resolved"))
    shown.update(primary=compact_connection(result["primary"]), fallback=compact_connection(result["fallback"]),
                 later=[compact_candidate(view) for view in result["later"][:LATER_SHOWN]], later_count=len(result["later"]),
                 connections_count=len(result["connections"]), detail="compact",
                 evidence={key: evidence[key] for key in ("id", "kind", "source", "fetched_at", "valid_until", "stale", "synthetic")})
    return shown


def candidate_views(routes, primary: dict | None, target: dict, tz: ZoneInfo, language: str, stored: bool = False) -> list[dict]:
    """The first choice and the routes to compare, one entry per distinct connection: route (first_choice, via_station,
    fastest; several when they coincide), label, via (the station), latest time to leave, arrival, ticket."""
    labels = {"first_choice": "主选" if language == "zh" else "first choice",
              "fastest": "最快" if language == "zh" else "fastest"}
    shown: dict[tuple, dict] = {}

    def add(route: str, station: dict, view: dict):
        key = (view["leave"], view["reach"], tuple((leg["line"], leg["depart"]) for leg in view["legs"] if not leg["walk"]))
        label = (f"经 {station.get('name_local') or station.get('name')} 坐火车" if language == "zh"
                 else f"by train from {station.get('name_local') or station.get('name')}") if route == "via_station" else labels[route]
        if key in shown:
            shown[key]["route"].append(route)
            shown[key]["label"] += "、" + label if language == "zh" else ", " + label
            return
        entry = dict(view, route=[route], label=label, past_plan_target=view.get("past_plan_target", False))
        if route == "via_station":
            entry["via"] = station.get("name_local") or station.get("name")
        entry["ticket"] = ticket(view, language, stored)
        shown[key] = entry

    if primary is not None:
        add("first_choice", {}, primary)
    for route, station, itinerary in routes:
        view = views.connection_view(itinerary, tz, language)
        view.update(reaches_plan_target=itinerary.arrive <= target["plan_by"], past_plan_target=itinerary.arrive > target["plan_by"],
                    within_limit=itinerary.arrive <= (target["limit"] or target["plan_by"]))
        add(route, station, view)
    return list(shown.values())


def transit_summary(shown: list[dict], window: dict, language: str) -> str:
    def _leave(view: dict) -> str:
        return views.day_prefix(view, language) + view["leave"]

    rides = [f"{ride_text(view, language)}" + (f"（{_leave(view)} 出门，{view['reach']} 到）" if language == "zh"
                                                 else f" (leave {_leave(view)}, arrive {view['reach']})") for view in shown]
    return window["text"] + ("：" if language == "zh" else ": ") + ("、" if language == "zh" else ", ").join(rides) if rides else window["text"]


# --- transit until (A9, D-64): one continuous window, every departure in it --------------------------------------------------

def window_until(itineraries: list[Itinerary], start: datetime, until: datetime, limited: str | None, pages: int,
                 tz: ZoneInfo, language: str) -> dict:
    """The span an until search covered: from `start`, chained page by page without gaps (each page from the last
    departure found), to `until` when the results pass it (`covered`), else to the last departure found — with the
    reason it stopped (the daily budget, or no more departures in the data). Nothing after `to` was searched."""
    covered = bool(itineraries) and max(itinerary.depart for itinerary in itineraries) >= until
    last = max((itinerary.depart for itinerary in itineraries), default=None)
    to = until if covered else last
    begin, end = views.clock(start, tz), views.clock(until, tz)
    # A16 (quality judge 8): said in the user's words, not the lookup's (“连续查全，24 班”); the reason a search stopped
    # early stays in `limited`
    if language == "zh":
        if not itineraries:
            text = f"{begin} 起时刻表里没找到车，不等于没有车"
        elif covered:
            text = f"{begin} 到 {end} 之间出发的车都在这里；{end} 之后的没查"
        elif limited:
            text = f"只查到 {views.clock(last, tz)} 出发的车（查询次数到上限），之后的没查"
        else:
            text = f"{views.clock(last, tz)} 之后时刻表里没再找到车，不等于没有更晚的"
    else:
        if not itineraries:
            text = f"Nothing found in the timetable from {begin}; that does not mean there is none"
        elif covered:
            text = f"These are all the departures from {begin} to {end}; nothing after {end} was searched"
        elif limited:
            text = f"Searched only up to the {views.clock(last, tz)} departure (the search limit was reached); nothing after it"
        else:
            text = f"Nothing more found in the timetable after {views.clock(last, tz)}; that does not mean there is nothing later"
    return {"from": views.stamp(start, tz), "to": views.stamp(to, tz) if to else None, "by": "departure",
            "count": len(itineraries), "text": text, "continuous": bool(itineraries) and not limited, "covered": covered,
            "until": views.stamp(until, tz), "pages": pages, **({"limited": limited} if limited else {})}


UNTIL_SHOWN = 10  # departures an until answer lists in full; arguments.offset pages on (2026-12-12 replay: an 18-hour
# window came back as 99,000 characters, which a chat host saves to a file instead of reading)
EVIDENCE_SHOWN = ("id", "kind", "source", "fetched_at", "valid_until", "stale", "notes", "date", "facts")


def until_page(shown: dict, evidence: dict, offset: int, told_from: int, language: str) -> dict:
    """One page of an until answer: UNTIL_SHOWN connections and their sentences from `offset`; the window, the summary
    (every departure's boarding time) and the stored evidence stay whole. `told_from` is where the per-departure
    sentences start in shown["sentences"]. Says how many follow and how to get them."""
    total = len(shown["connections"])
    if offset > total or (offset and offset == total):
        raise ValueError(f"Invalid query arguments: arguments.offset is {offset}, but this window has {total} departures "
                         f"(positions 0 to {max(total - 1, 0)})")
    end = offset + UNTIL_SHOWN
    sentences = shown["sentences"]
    told = sentences[told_from:told_from + total]
    page = dict(offset=offset, shown=len(shown["connections"][offset:end]), total=total, more=max(0, total - end))
    if page["more"]:
        page.update(next_offset=end, how=(
            f"还有 {page['more']} 班没列全（summary 里有每班的上车时刻）：同样的参数加 offset={end} 取下一页，"
            "30 分钟内从缓存取，不再查一次" if language == "zh" else
            f"{page['more']} more departures are not listed in full (summary has each boarding time): send the same "
            f"arguments with offset={end}; within 30 minutes they come from the cache, no new search"))
    shown.update(connections=shown["connections"][offset:end], page=page,
                 sentences=sentences[:told_from] + told[offset:end] + sentences[told_from + total:])
    return dict({key: evidence[key] for key in EVIDENCE_SHOWN if key in evidence}, connections_stored=total)


def window_summary(shown: list[dict], window: dict, language: str) -> str:
    """An until window as one sentence a host copies: every departure up to `until` (boarding time and line), the next
    one after it when the search found one, and how far the search went — “Wien Hauptbahnhof → Flughafen Wien
    Bahnhof：22:53 REX 7、…、00:53 REX 7；再下一班 04:22 开；从 21:00 到 01:00 连续查全…”。"""
    until = aware(window["until"]) if window.get("until") else None
    rides = [view for view in shown if not view["cancelled"]]
    within = sorted((view for view in rides if until is None or aware(view["leave_at"]) <= until),
                    key=lambda view: (view["boards"] or {}).get("at") or view["leave_at"])
    after = next((view for view in rides if view not in within), None)

    def board(view):
        return f"{(view['boards'] or {}).get('time') or view['leave']} {(view['boards'] or {}).get('line') or ''}".strip()

    first = (within or rides or [None])[0]
    named = f"{(first['boards'] or {}).get('stop')} → {(first['alights'] or {}).get('stop')}" if first else ""
    listed = ("、" if language == "zh" else ", ").join(board(view) for view in within)
    if after is not None:
        listed += (f"；再下一班 {board(after)} 开" if language == "zh" else f"; the next leaves {board(after)}")
    if not listed:
        return window["text"]
    return (f"{named}：{listed}；{window['text']}" if language == "zh" else f"{named}: {listed}; {window['text']}")


# --- demo data and frames (A10, D-67) ---------------------------------------------------------------------------------------

DEMO = {"zh": "（虚构演示数据，不能用于出行）", "en": "(Fictional demo data, not for travel) "}


def demo_marked(result: dict, language: str) -> dict:
    """Synthetic data says so at the head of every sentence, the first line and the summary, whatever copies them."""
    mark = DEMO.get(language, DEMO["en"])
    result["sentences"] = [mark + sentence for sentence in result.get("sentences") or []]
    for key in ("summary", "first_line"):
        if result.get(key):
            result[key] = mark + result[key]
    return result


def frame_of(kind: str, shown: list[dict | None], first_line: str | None, arguments: dict, *, targets=(), last=()) -> dict:
    """The frame for the second part's first line (arrival_deadline, boarding_time or
    last_connection), the times a “最晚/末班” there may name (each connection's leaving and boarding time and its rides'
    departures), the target times a “HH:MM 前” may name, the times of the last connections (last_connection) and the
    server's first line, which is the fix."""
    shown = [view for view in shown if view]
    times = {time for view in shown for time in [view.get("leave"), (view.get("boards") or {}).get("time"),
                                                  *(leg["depart"] for leg in view.get("legs", []) if not leg.get("walk"))] if time}
    return dict(kind=kind, origin=arguments.get("origin"), destination=arguments.get("destination"), times=sorted(times),
                targets=sorted({time for time in targets if time}), last=sorted(set(last)), first_line=first_line)


# --- tonight's last connection (A10, D-67): latest_departure without a deadline --------------------------------------------

SERVICE_END = "03:00"  # "tonight" ends at this local time; the night's last departures run before it
LAST_SPAN = timedelta(hours=6)  # the continuous search starts at most this long before tonight's end
LAST_PAGES = 8  # route searches (of the daily budget) one last-connection answer may use
NIGHT_GAP = timedelta(hours=2)  # "the last one tonight" only when the next departure is at least this much later
# 11-04 quality judge: “夜里一直有车到机场” while nothing left between the 00:53 train and the 02:52 U1 to the airport bus.
# “All night” only when no two departures in a row (tonight's and the next after it) are further apart than this.
SERVICE_HOLE = timedelta(minutes=60)
NODE_HOURS = 36  # the destination's hard node that still binds lies within this after now
# A16 (quality judge 8, 3 of 3 runs): one line said one thing at most once. The first line no longer carries the next
# time to keep (“…（最晚 00:13 出门）；之后要守的时间：你计划明早 05:45 前到（留的余量）：…05:45 前到…（计划留的余量；…）”):
# the deadline and the plan's margin get a line each; the next connection is named by when to leave, never by its first
# ride (“下一班 凌晨 03:16 U6 开”, a line that does not reach the airport); “在这次的查询结果里” and “连续查全，N 班” are
# the lookup's words, not the user's.
LAST_SAY = {"zh": dict(last="今晚最后一班：{sentence}", regular="不用另买票的最后一班：{sentence}",
                       rail="火车最后一班 {board}：{sentence}", rail_how="这班火车怎么坐：{sentence}",
                       through="{until} 前最后开的是：{sentence}；{until} 之后也有车，下一班 {next}",
                       all_night="今晚不用赶：夜里一直有车到 {destination}", all_night_rail="；火车最后一班 {board}（{leave}）",
                       node="之后要守：{node}", margin="你计划留的余量：{text}", margin_time="{when}{time} 前，{text}",
                       partial="查到的班次里最后开的是：{sentence}", next="；下一班 {next}",
                       node_external="{when}{time} {text}", node_unmarked="{when}{time} {text}", unchecked="存档，没核",
                       failed="这次没查到班次（{why}）：还有没有车、几点走都没核，出发前在交通 App 里查",
                       timeout="查询超时", unavailable="数据源没回应",
                       node_latest="{when}直接从 {origin} 去：{sentence}（今晚就到 {destination} 的话用不上）",
                       no_node="计划里没有到 {destination} 之后要守的时间", night="凌晨 ", morning="明早 ", tomorrow="明天 ",
                       plan_found="计划里的 {time} {line} 赶得上：{leave}",
                       plan_way="；计划的 {leave} 出门那条（存的走法）也赶得上，想早走就照它",
                       plan_way_missing="；计划的 {leave} 出门那条（存的走法）这次没在结果里，照这条走",
                       plan_found_as="计划里的 {time} {line} 赶得上（时刻表里叫 {found}）：{leave}",
                       plan_missing="计划里的 {time} {line} 这次没在时刻表数据里找到（可能没收录，或车次号不同）：要坐它，先在 {app}核一下",
                       app="交通 App", step="按你先去{name}算（你说的“{said}”）",
                       leave="{leave} 出门", latest="最晚 {leave} 出门", closing="{closes} 关门出来（按存的营业时间），走到 {stop}",
                       closing_ride="{closes} 关门出来（按存的营业时间），走到 {stop} 坐 {board} 的 {line}", board="{board} 在 {stop} 上车",
                       latest_board="最晚 {board} 在 {stop} 上车", reach="，{reach} 到", boarded="：{lines}，{stop} 开",
                       way_unknown="；之后怎么换车没查到，在 {app}搜 {origin} → {destination}",
                       gap="今晚到 {destination} 的车夜里有空档：{before}；之后要等到 {when}{after}（{lines}，{reach} 到）",
                       gap_rail="火车最后一班 {board}（{leave}）", gap_last="空档前最后一班 {board}（{leave}）", gap_join=" 接 "),
            "en": dict(last="Tonight's last connection: {sentence}", regular="The last one without an extra ticket: {sentence}",
                       rail="The last train, {board}: {sentence}", rail_how="How to take that train: {sentence}",
                       through="The last one before {until} is — {sentence}; services go on after {until}, the next: {next}",
                       all_night="No need to hurry tonight: services run all night to {destination}",
                       all_night_rail="; the last train {board} ({leave})", node="Then keep: {node}",
                       margin="Your plan's margin: {text}", margin_time="by {when}{time}, {text}",
                       partial="The latest found: {sentence}", next="; the next: {next}",
                       node_external="{when}{time} {text}", node_unmarked="{when}{time} {text}", unchecked="archived, not checked",
                       failed="The departures could not be looked up ({why}): whether anything runs and when to leave are not "
                              "checked; check the transit app before leaving",
                       timeout="the lookup timed out", unavailable="the data source did not answer",
                       node_latest="Straight from {origin} {when}: {sentence} (not needed if you reach {destination} tonight)",
                       no_node="The plan keeps no time after reaching {destination}", night="tonight ", morning="tomorrow morning ",
                       tomorrow="tomorrow ", plan_found="The plan's {time} {line} can be caught: {leave}",
                       plan_way="; the plan's own way, leaving at {leave} (stored), catches it too: take it to leave earlier",
                       plan_way_missing="; the plan's own way, leaving at {leave} (stored), is not in these results: take this one",
                       plan_found_as="The plan's {time} {line} can be caught (the timetable calls it {found}): {leave}",
                       plan_missing="The plan's {time} {line} was not found in the timetable data this time (it may be missing, or "
                                    "numbered differently): to take it, check it in {app} first", app="the transit app",
                       step="Counted from {name}, where you go next (you said “{said}”)",
                       leave="leave {leave}", latest="leave by {leave}", closing="out at closing, {closes} (stored opening hours), walk to {stop}",
                       closing_ride="out at closing, {closes} (stored opening hours), walk to {stop} for the {board} {line}", board="board at {stop} at {board}",
                       latest_board="board at {stop} by {board}", reach=", arrive {reach}", boarded=": {lines}, which leaves {stop}",
                       way_unknown="; how to go on from there was not found: search {origin} → {destination} in {app}",
                       gap="Services to {destination} stop for a while tonight: {before}; the next one after that: {when}{after} "
                           "({lines}, arrive {reach})",
                       gap_rail="the last train {board} ({leave})", gap_last="the last one before the gap {board} ({leave})",
                       gap_join=" then ")}


def tonight_end(arguments: dict, start: datetime, tz: ZoneInfo) -> datetime:
    """Where "tonight" ends: `until` (an HH:MM earlier than `start` is the next day), else the next SERVICE_END."""
    if arguments.get("until"):
        until = moment(arguments["until"], arguments.get("date") or start.astimezone(tz).date().isoformat(), tz, "until")
        if until <= start:
            if len(arguments["until"]) == 5 and not arguments.get("date"):
                return until + timedelta(days=1)
            raise ValueError(f"Invalid query arguments: arguments.until must come after the search start, got {arguments['until']!r}")
        return until
    day = start.astimezone(tz).date()
    for offset in (0, 1, 2):
        found = local_instant((day + timedelta(days=offset)).isoformat(), SERVICE_END, tz.key)
        if found is not None and found > start:
            return found
    return start + LAST_SPAN


def node_after(plan: dict | None, destination: str, after: datetime) -> tuple[str, dict, datetime] | None:
    """The plan's next time to be at the destination after `after` (within NODE_HOURS): a node at that place that is
    not a boarding time (ANCHOR_MEANINGS)."""
    place = match_place(plan, destination)
    if place is None:
        return None
    found = [(day, anchor, instant) for day, anchor, instant in anchors(plan) if instant is not None
             and after < instant <= after + timedelta(hours=NODE_HOURS) and anchor.get("place") == place["id"]
             and anchor_meaning(anchor) == "arrival_deadline"]
    return min(found, key=lambda entry: entry[2], default=None)


def own_words(text: str | None, language: str) -> str:
    """An anchor's own words without any stored last/only/late claim (A11: after a lookup that timed out, the quoted
    archive “计划里写过‘只剩 23:53 末班’” became the answer); the claims stay in turn's hard nodes, marked as archive."""
    from tripwright.render.labels import claim_parts, split_claims

    marked = claim_parts(text or "")
    kept = re.sub(r"（\s*）|\(\s*\)", "", "".join(part for part in split_claims(text or "") if part not in marked)).strip(" ；;，,")
    return kept or ("计划里存的时刻" if language == "zh" else "a time stored in the plan")


def marked(text: str, mark: str, language: str) -> str:
    """`text` with a mark said once: inside its own closing bracket when it ends with one (A16: “（起飞前 40 分钟；存档，
    没核）”, never “（起飞前 40 分钟）（存档，没核）”), else in a bracket of its own."""
    if language == "zh":
        return f"{text[:-1]}；{mark}）" if text.endswith("）") else f"{text}（{mark}）"
    return f"{text[:-1]}; {mark})" if text.endswith(")") else f"{text} ({mark})"


MARGIN_WORDS = re.compile(r"余量|margin|buffer", re.I)
BRACKETED = re.compile(r"（([^（）]*)）|\(([^()]*)\)")


def margin_text(text: str | None, when: str, time: str, language: str) -> str:
    """A plan target (deadline: plan) as the answer says it, once (A16, quality judge 8: “你计划明早 05:45 前到（留的余量）：
    …05:45 前到…（计划留的余量；…）”): “你计划留的余量：” and the node's own words with the day word at their time; a
    bracketed “计划留的余量” of the stored words is left out (the field says it); the time comes first when the words
    have none."""
    said = LAST_SAY.get(language, LAST_SAY["en"])

    def kept(match):
        zh = match.group(1) is not None
        parts = [part.strip() for part in re.split(r"[；;]", match.group(1) if zh else match.group(2))
                 if part.strip() and not MARGIN_WORDS.search(part)]
        return "" if not parts else f"（{'；'.join(parts)}）" if zh else f" ({'; '.join(parts)})"

    words = re.sub(r"  +", " ", BRACKETED.sub(kept, own_words(text, language))).strip()
    if time not in words:
        words = said["margin_time"].format(when=when, time=time, text=words)
    elif when and f"{when.strip()} {time}" not in words:
        words = words.replace(time, f"{when}{time}", 1)
    return said["margin"].format(text=words)


# A16 (quality judge 8): “00:47 18 <站名>” read as a time and a number; a tram's number is a route.
NAMED_MODES = ("tram",)
# A16 (quality judge 8, 3 of 3 runs): “22:00 关门” beside “22:11 出门”. From an origin that closes before a connection
# leaves, the user walks out at closing; up to this wait for the first ride that is how it is said, longer the boarding.
# S4h-a (stage 4 exit judge): the closing time is the stored opening hours, no lookup's, and the sentence says so; a line
# marked 核过 that copies it passed no check (“22:00 不在工具查到的结果里”), and every run dropped the time to leave the gym.
CLOSE_WAIT = timedelta(minutes=30)


def named_lines(view: dict, language: str) -> dict:
    """A connection whose tram lines read as routes in Chinese (“18 路”), for its sentence only; the view keeps the
    provider's line."""
    if language != "zh":
        return view
    return dict(view, legs=[dict(leg, line=f"{leg['line']} 路") if not leg["walk"] and leg.get("mode") in NAMED_MODES
                            and re.fullmatch(r"\d{1,3}", str(leg.get("line") or "")) else leg for leg in view["legs"]])


def first_ride(view: dict) -> dict | None:
    return next((leg for leg in view["legs"] if not leg["walk"]), None)


def ride_chain(view: dict, language: str) -> str:
    """A connection's rides by line, in order: “U6 接 S1 接 VAB 5”."""
    said = LAST_SAY.get(language, LAST_SAY["en"])
    return said["gap_join"].join(leg["line"] or leg["mode"] for leg in named_lines(view, language)["legs"] if not leg["walk"])


def boarded_rides(view: dict, language: str) -> str:
    """“：U4 接 FlixBus N877，Vienna Central Station 开”: every ride of a connection with changes and where its last
    ride leaves; "" for one ride."""
    rides = [leg for leg in view["legs"] if not leg["walk"]]
    if len(rides) < 2:
        return ""
    return LAST_SAY.get(language, LAST_SAY["en"])["boarded"].format(lines=ride_chain(view, language), stop=rides[-1]["from"])


def origin_closes(plan: dict | None, origin: str, start: datetime, tz: ZoneInfo) -> datetime | None:
    """When the lookup's origin closes, from its stored opening_hours, if it is open at `start` (the user may be inside
    until then); None when it stores no hours, is closed already or is no place of the trip. Its `hours` sentence is not
    read (A11: the service does not guess from words)."""
    place = match_place(plan, origin)
    if not place or not place.get("opening_hours"):
        return None
    local = start.astimezone(tz)
    is_open, closes = opening_at(place["opening_hours"], local.weekday(), local.hour * 60 + local.minute)
    if not is_open or closes is None:
        return None
    return local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(minutes=closes)


def leave_words(view: dict, closes: datetime | None, tz: ZoneInfo, language: str, *, latest: bool = False,
                ride: bool = False, named: bool = False, way: bool = False) -> str:
    """When to set off on a connection: “{leave} 出门” (“最晚 …” with `latest`). From an origin closing before that (A16):
    out at closing and walk to the first stop when its ride leaves within CLOSE_WAIT of the closing (`ride`: naming that
    ride), else the first ride's boarding alone. With `named` (the sentence names the connection's last ride,
    train_ride), words that name the first ride's stop go on with every ride and where the named one leaves when
    the two are not one ride (boarded_rides; 11-04 quality judge, 3 of 3 runs: “空档前最后一班 01:25 FlixBus N877（最晚
    00:56 在 Wien Friedensbrücke 上车）” was answered “在 Wien Friedensbrücke 上 FlixBus”; the U4 boards there). With
    `way` (no other line of the answer says how to take this connection), every form of the words does."""
    said = LAST_SAY.get(language, LAST_SAY["en"])
    board = first_ride(view)
    if closes is None or board is None or aware(view["leave_at"]) <= closes:
        return said["latest" if latest else "leave"].format(leave=view["leave"]) + (boarded_rides(view, language) if way else "")
    if aware(board["depart_at"]) - closes <= CLOSE_WAIT:
        line = named_lines(dict(view, legs=[board]), language)["legs"][0]["line"] or ""
        text = said["closing_ride" if ride and line else "closing"].format(closes=views.clock(closes, tz), stop=board["from"],
                                                                            board=board["depart"], line=line)
    else:
        text = said["latest_board" if latest else "board"].format(board=board["depart"], stop=board["from"])
    return text + (boarded_rides(view, language) if named or way else "")


def connection_sentence(view: dict, language: str, closes: datetime | None = None, tz: ZoneInfo | None = None, *,
                        latest: bool = False, toward: bool = False) -> str:
    """views.sentence with tram lines named (with `toward`, each ride's direction), and the time to set off as
    leave_words says it (A16; “最晚 …” with `latest`)."""
    text = views.sentence(named_lines(view, language), language, toward)
    lead = views.words(language)["leave"].split("{changes}")[0].format(leave=view["leave"])  # “22:11 出门，”
    late = closes is not None and aware(view["leave_at"]) > closes
    if first_ride(view) is None or not text.startswith(lead) or not (late or latest):
        return text
    head = leave_words(view, closes, tz, language, latest=latest)
    return (head if language == "zh" else head[:1].upper() + head[1:]) + lead[-1 if language == "zh" else -2:] + text[len(lead):]


def chain_break(view: dict) -> int | None:
    """The first leg of a connection that does not start where the leg before it ends; None when they all join up."""
    legs = view["legs"]
    return next((index for index in range(1, len(legs))
                 if str(legs[index - 1]["to"]).casefold() != str(legs[index]["from"]).casefold()), None)


def way_sentence(view: dict, language: str, closes: datetime | None, tz: ZoneInfo, app: str) -> str:
    """The whole way of a connection from where the user sets off (11-04 quality judge): when to set off, every ride
    with its direction, where to get off and change, the arrival. Where its legs do not join up, the rides up to there
    and that the rest was not found, with what to search in `app`; it never reads as a direct ride."""
    broken = chain_break(view)
    if broken is None:
        return connection_sentence(view, language, closes, tz, toward=True)
    said, legs = LAST_SAY.get(language, LAST_SAY["en"]), view["legs"]
    rides = [leg for leg in named_lines(dict(view, legs=legs[:broken]), language)["legs"] if not leg["walk"]]
    head = leave_words(view, closes, tz, language)
    shown = views.words(language)["then"].join(views.leg_line(leg, language, True) for leg in rides)
    rest = next((leg for leg in legs[broken:] if not leg["walk"]), legs[broken])
    named = app + (" " if language == "zh" and app[-1:].isascii() else "")
    unknown = said["way_unknown"].format(app=named, origin=legs[broken - 1]["to"], destination=rest["from"])
    return (head if language == "zh" else head[:1].upper() + head[1:]) + ("，" + shown if language == "zh" and shown else
                                                                         ", " + shown if shown else "") + unknown


def lookup_failed(why: str, language: str) -> dict:
    """What a latest_departure or transit lookup that failed or timed out says (A11): that nothing was checked, never a
    stored “末班、只剩” in place of the lookup (replay: the timed-out lookup was answered with the plan's “23:53 末班”)."""
    said = LAST_SAY.get(language, LAST_SAY["en"])
    line = said["failed"].format(why=said[why])
    return dict(first_line=line, sentences=[line],
                alternative="Say these departures are not checked and where to check them; a last/only claim the plan stores is no answer.")


def day_word(moment_at: datetime, now_at: datetime, tz: ZoneInfo, language: str) -> str:
    """"" for the day of `now_at`, “凌晨 ”/“明早 ”/“明天 ” for the next, else “MM-DD ”."""
    said, local, today = LAST_SAY.get(language, LAST_SAY["en"]), moment_at.astimezone(tz), now_at.astimezone(tz).date()
    if local.date() == today:
        return ""
    if local.date() == today + timedelta(days=1):
        return said["night"] if local.hour < 4 else said["morning"] if local.hour < 12 else said["tomorrow"]
    return local.strftime("%m-%d ")


def _normalize_fare_quote(text: str | None) -> str:
    """Normalize a fare quote for exact-match dedupe: collapse whitespace, case-fold, and strip trailing `.`, `,`, `;`."""
    collapsed = re.sub(r"\s+", " ", str(text or "")).strip().casefold()
    return re.sub(r"[\s.,;。，；]+$", "", collapsed)


FARE_REUSE_WINDOW = timedelta(minutes=15)


def _same_web_record(record: dict, new: dict) -> bool:
    page = lambda url: re.sub(r"^https?://(www\.)?", "", str(url or "")).rstrip("/").split("#")[0]
    letters = lambda text: re.sub(r"\s+", " ", str(text or "")).strip().casefold()
    if record.get("kind") != "web" or page(record.get("url")) != page(new["url"]):
        return False
    quote = letters(new["quote"])
    old = letters(record.get("quote"))
    if not old or not quote:
        return False
    unlinked = not page(new.get("url"))
    if unlinked and (
        letters(record.get("source")) != letters(new.get("source"))
        or letters(record.get("claim")) != letters(new.get("claim"))
    ):
        return False
    if record.get("type") == "fare" or new.get("type") == "fare":
        if record.get("type") != new.get("type"):
            return False
        # Unified fare dedupe across real pages, replaced prefilled pages, and unlinked records:
        # require exact equality after collapsing whitespace, case-folding, and stripping trailing
        # periods/commas/semicolons — never parse prices from prose and never substring-match quotes.
        old_fare = _normalize_fare_quote(old)
        new_fare = _normalize_fare_quote(quote)
        if not old_fare or not new_fare or old_fare != new_fare:
            return False
        if record.get("fetched_at") and new.get("fetched_at"):
            if abs(aware(new["fetched_at"]) - aware(record["fetched_at"])) >= FARE_REUSE_WINDOW:
                return False
    elif unlinked:
        if old != quote:
            return False
    elif not (old == quote or old in quote or quote in old):
        return False
    if record.get("valid_until") and aware(record["valid_until"]) <= aware(new["fetched_at"]):
        return False
    if new.get("counts_as_checked") and not record.get("counts_as_checked"):
        return False
    if record.get("not_counted") != new.get("not_counted"):
        return False
    if record.get("date") != new.get("date"):
        return False
    for field in ("place", "from", "to"):
        old_val, new_val = record.get(field), new.get(field)
        if old_val != new_val:
            if not (old_val and new_val):
                return False
            from tripwright.render import links
            try:
                old_resolved = links.fare_place(old_val, field=field)
            except ValueError:
                old_resolved = None
            try:
                new_resolved = links.fare_place(new_val, field=field)
            except ValueError:
                new_resolved = None
            if old_resolved is not None and new_resolved is not None:
                if old_resolved != new_resolved:
                    return False
            elif old_resolved is None and new_resolved is None:
                if links.folded(old_val) != links.folded(new_val):
                    return False
            else:
                return False
    if record.get("place_id") != new.get("place_id") or record.get("binding") != new.get("binding"):
        return False
    if bool(record.get("pending_binding")) != bool(new.get("pending_binding")):
        return False
    if new.get("pending_binding") and record.get("target") != new.get("target"):
        return False
    if set(record.get("facts") or []) != set(new.get("facts") or []):
        return False
    return True


# An opening_hours record with no target counts for no planned block (checks.evidence_status matches only a record bound
# to the block). The 33rd replay set (fix46): 6 must-go venues were recorded this way before any plan existed, quote on
# the page, and the reply said only "Recorded only"; none of the hosts recorded them again with propose's target, and all
# 6 stayed unverified at commit. Said only when the page was read and the quote found there: that is a record that would
# count if it were bound.
CLOSURE_NOTICE = ("Recorded: the page announces a closure. It counts as checked, and as nothing's opening hours: a visit planned for the "
                  "days it covers has to move, and the user is told first.")
UNBOUND_HOURS = ("Recorded, quote found on the page, but tied to no planned block, so it does not count for any block's opening "
                 "hours. To count it: after propose, record it again with the target tell_user.verify gives for that block (the "
                 "same url and quote); before propose, add target={block_id you will propose, date, place_id, "
                 "fact:'opening_hours'} to stage it. No plan or locked field changed.")
# With a plan saved, a target is looked for in that plan and in the fresh drafts, so a block that is in neither cannot
# be staged (pr46-review: following UNBOUND_HOURS then failed with "Fact target is absent from this plan or date").
UNBOUND_HOURS_SAVED = ("Recorded, quote found on the page, but tied to no planned block, so it does not count for any block's "
                       "opening hours. A plan is saved, so a target must name a block of that plan or of a fresh draft: if the "
                       "block is in the saved plan, record it again with target={block_id, date, place_id, fact:'opening_hours'}; "
                       "if not, propose first, then record it again with the target tell_user.verify gives (the same url and "
                       "quote). No plan or locked field changed.")
UNBOUND_HOURS_AUTOBIND = ("Recorded, quote found on the page; because place is set, propose and commit will bind it "
                          "automatically to matching blocks of that place whose date is covered by these hours. "
                          "No plan or locked field changed.")
NOT_IN_PLAN = ("{error}: the block is not in the saved plan, in the draft target.draft_id names, or in a fresh draft. "
               "Propose the plan with that block first, then record this again with the target tell_user.verify gives")


def stored_web(store: Store, owner: str, new: dict) -> dict | None:
    """An earlier web record of the same page whose quote matches the new one (for `type="fare"`, exact equality after
    collapsing whitespace, case-folding, and stripping trailing `.`, `,`, `;` across real, replaced-prefill, and
    unlinked records, with `url=None` also requiring matching source and claim; for other web types, quote equality or
    containment), still valid, and that counts as checked whenever the new one does; None when there is none."""
    for record in store.all("evidence", owner):
        if _same_web_record(record, new):
            return record
    return None


FARE_NOTICE = ("Links only: the service fetched no page and no price. Give the user the links; a price read on one of "
               "these pages or from a connected fare tool is recorded with query(kind=\"web_evidence\", "
               "type=\"fare\"), once per price, with its currency in the quote; it is current for 12 hours.")


def fare_links(arguments: dict, language: str, plan: dict | None = None, *, seen: list[tuple] | None = None,
               told: set | None = None) -> dict:
    """query(kind="links"): prefilled fare search links (render.links), built offline. The deployment's own Skyscanner
    partner ID, if it has one, comes from TRIPWRIGHT_SKYSCANNER_PARTNER_ID. Legs that put a night on the way
    (stays.nights: one leg reaches a place, the next leaves it a day or two later) add `stay`, right after `kind`: the
    night, the step, the trivago call and stay links for it, and its recording call (2026-12-13)."""
    from tripwright.render import links
    legs = [(leg["from"], leg["to"], leg["date"]) for leg in arguments.get("legs") or [] if leg_by(leg.get("by", "air")) == "air"]
    ground = [(leg["from"], leg["to"], leg["date"]) for leg in arguments.get("legs") or [] if leg_by(leg.get("by")) == "ground"]
    place = arguments.get("place")
    if isinstance(place, dict):
        place = place.get("name")
    unlinked: list[dict] = []
    try:
        rows = links.search_links(legs=legs or None, ground=ground or None, place=place, checkin=arguments.get("checkin"), checkout=arguments.get("checkout"),
                                  adults=arguments.get("adults", 1), rooms=arguments.get("rooms", 1), currency=arguments.get("currency"),
                                  partner=os.environ.get("TRIPWRIGHT_SKYSCANNER_PARTNER_ID") or None, gaps=unlinked)
    except ValueError as error:
        raise ValueError(f"Invalid query arguments: {error}") from None
    if unlinked and language == "zh":
        from tripwright import fares
        for gap in unlinked:
            listed = "、".join(repr(place) for place in gap["missing"])
            gap["note"] = f"服务表里没有 {listed} 的 Omio/FlixBus 搜索号，请到运营方网站直接搜。" + fares.GROUND_FIRST["zh"]
    names = {"skyscanner": "Skyscanner", "google-flights": "Google Flights", "booking": "Booking.com", "omio": "Omio",
             "flixbus": "FlixBus", "airbnb": "Airbnb", "hostelworld": "Hostelworld", "vio": "Vio"}
    views = dict(zh=dict(day="当天结果", month="整月价格", multicity="多程", search="搜索结果"),
                 en=dict(day="results", month="month of prices", multicity="multi-city", search="search results"))["zh" if language == "zh" else "en"]
    if rows:
        summary = ("比价链接（已填好行程与日期；价格在页面上，服务没查价）：" if language == "zh" else
                   "Fare search links (route and dates filled in; prices are on the pages, the service looked up none): ") + \
            ("；" if language == "zh" else "; ").join(f"{names[row['site']]} {views[row['view']]}" for row in rows)
        if unlinked:
            summary += (f"；另有 {len(unlinked)} 段无地面搜索号，请到运营方网站搜（见 unlinked）" if language == "zh" else
                        f"; {len(unlinked)} ground leg(s) have no search ID in the table — search the operator's site directly (see unlinked)")
    else:
        summary = (f"暂无可生成的地面搜索链接（{len(unlinked)} 段在服务表里无搜索号，请到运营方网站搜，见 unlinked）。" if language == "zh" else
                   f"No prefilled ground search links ({len(unlinked)} leg(s) have no search ID in the table; search the operator's site directly, see unlinked).")
    # a name given for a flight leg, and the code the link used for it (2026-12-12), so the host can say which airport
    codes = {given: links.code(given) for origin, destination, _ in legs for given in (origin, destination)
             if links.code(given) != given.strip().upper()}
    # the next step written out (2026-12-12): hosts given only FARE_NOTICE recorded no price
    from tripwright import fares, stays
    own = [
        (
            stays.ground_leg_end(leg["from"]) if leg_by(leg.get("by", "air")) == "ground" else leg["from"],
            stays.ground_leg_end(leg["to"]) if leg_by(leg.get("by", "air")) == "ground" else leg["to"],
            leg["date"],
            leg_by(leg.get("by", "air")),
        ) + ((leg["arrive"],) if leg.get("arrive") else ())
        for leg in arguments.get("legs") or []
    ]
    every = list(dict.fromkeys(own + list(seen or [])))
    anchor_dates = [d for leg in own for d in (stays.day(leg[2]), stays.day(leg[4]) if len(leg) > 4 else None) if d]
    if not anchor_dates:
        anchor_dates = [d for key in ("checkin", "checkout") if (d := stays.day(arguments.get(key)))]
    every = stays.relevant_legs(every, anchor_dates, plan=plan)
    # a ride alone (`arrive`) is a night planned on board too (2026-12-15)
    found = stays.nights(every, booked=stays.plan_legs(plan)[1]) if len(every) > 1 or any(len(leg) > 4 for leg in every) else []
    # a night this call's legs make, or one not told yet; not every night of the session again in each links answer
    mine = {f"{origin} → {destination} {day}" for origin, destination, day, *_ in own}
    if told is not None:
        found = [said for night in found if (said := stays.to_say(night, told, mine)) is not None]
        told.update(key for night in found for key in stays.said_keys(night))
    stay = {"stay": stays.block(found, language, adults=arguments.get("adults", 1), currency=arguments.get("currency"))} \
        if found else {}
    return dict(status="links", kind="links", **stay, links=rows, **({"unlinked": unlinked} if unlinked else {}),
                summary=summary, notice=FARE_NOTICE,
                record=fares.RECORD["zh" if language == "zh" else "en"], **({"codes": codes} if codes else {}))


def _unmatched_fare_places(evidence: dict) -> list[dict]:
    """Return any `place`/`from`/`to` values on a recorded fare that did not match the service's place table."""
    if evidence.get("type") != "fare":
        return []
    from tripwright.render import links

    unmatched = []
    for field in ("place", "from", "to"):
        value = evidence.get(field)
        if not isinstance(value, str) or not value.strip():
            continue
        try:
            links.fare_place(value, field=field)
        except links.UnmatchedPlace as error:
            unmatched.append({"field": field, "value": value, "reason": error.reason})
    return unmatched


_NAIVE_ISO = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
_OFFSET_EXAMPLE = "2027-03-18T18:00+01:00"


def _naive_iso_keys(arguments: dict, keys: tuple[str, ...]) -> list[str]:
    found = []
    for key in keys:
        value = arguments.get(key)
        if not isinstance(value, str) or not _NAIVE_ISO.match(value):
            continue
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            continue
        if parsed.tzinfo is None:
            found.append(key)
    return found


def _localize_keys(arguments: dict, keys: tuple[str, ...], tz_name: str) -> dict:
    localized = dict(arguments)
    for key in _naive_iso_keys(localized, keys):
        parsed = datetime.fromisoformat(localized[key])
        instant = local_instant(parsed.date().isoformat(), parsed.time().isoformat(), tz_name)
        if instant is None:
            raise ValueError(f"Invalid query arguments: arguments.{key} is not a unique local time in {tz_name}; "
                             "add a timezone offset")
        localized[key] = instant.isoformat()
    return localized


def _utc_offset_label(moment_at: datetime) -> str:
    raw = moment_at.strftime("%z")
    return f"{raw[:3]}:{raw[3:]}" if len(raw) == 5 else raw


def _assumed_timezone_note(tz_name: str, origin_label: str, when: datetime, dest_tz: str | None,
                           dest_label: str | None, language: str) -> dict:
    origin_instant = when.astimezone(ZoneInfo(tz_name))
    origin_off = _utc_offset_label(origin_instant)
    dest_diff = False
    dest_off = None
    if dest_tz and dest_tz != tz_name:
        dest_instant = when.astimezone(ZoneInfo(dest_tz))
        if dest_instant.utcoffset() != origin_instant.utcoffset():
            dest_diff = True
            dest_off = _utc_offset_label(dest_instant)
    if language == "zh":
        text = f"未提供时区，按起点 {origin_label} 当地时间（{tz_name}）理解；以下时刻均按 {tz_name} 显示"
        if dest_diff:
            text += f"（终点 {dest_label or '终点'} 当地时区为 {dest_tz}，{dest_off}，与起点 {origin_off} 不同）"
        text += "。"
    else:
        text = f"No timezone given; interpreted in the origin's local time ({origin_label}, {tz_name}). Times below are in {tz_name}"
        if dest_diff:
            text += f" (destination {dest_label or 'destination'} is in {dest_tz}, {dest_off} vs origin {origin_off})"
        text += "."
    info = {"timezone": tz_name, "place": origin_label, "text": text}
    if dest_diff:
        info["destination_timezone"] = dest_tz
    return info


def _ambiguous_stop_response(ambiguous: dict[str, dict], language: str) -> dict:
    end_labels = {"origin": "起点" if language == "zh" else "origin",
                  "destination": "终点" if language == "zh" else "destination"}
    why_templates = {
        "zh": {
            "multiple_countries": "同名站点分布在多个国家，未能确定哪一国",
            "cross_country": "落到了与另一端不同的国家（{matched}，{cc}），未能确认",
            "closest_name": "仅按相近名称落到 {matched}（{cc}），未找到确定站点",
            "weak_match": "只对上 {matched}（{cc}），不像所写城市的车站",
            "multiple_stations": "只写了城市名，按 {matched} 查未找到班次；该城有多个大站",
        },
        "en": {
            "multiple_countries": "matching stops exist in multiple countries",
            "cross_country": "resolved to a different country from the other end ({matched}, {cc})",
            "closest_name": "matched only by closest name ({matched}, {cc})",
            "weak_match": "only matched {matched} ({cc}), not a station in that city",
            "multiple_stations": "bare city name matched {matched} with no connections found; this city has several main stations",
        },
    }
    said_why = why_templates["zh" if language == "zh" else "en"]
    sentences = []
    named_ends = []
    any_rail = False
    for end_name in ("origin", "destination"):
        if end_name not in ambiguous:
            continue
        info = ambiguous[end_name]
        has_rail = bool(info.get("has_rail_candidate", True))
        any_rail = any_rail or has_rail
        label = end_labels[end_name]
        named_ends.append(f"{label} {info['said']!r}")
        cc = info.get("matched_country") or ("未知国家" if language == "zh" else "unknown")
        why_text = said_why[info["why"]].format(matched=info["matched"], cc=cc)
        cands = []
        for cand in info["candidates"]:
            c_cc = cand.get("country") or ("未知国家" if language == "zh" else "unknown")
            meta = f"{c_cc}，{cand['area']}" if language == "zh" and cand.get("area") else (
                f"{c_cc}, {cand['area']}" if cand.get("area") else c_cc)
            if language == "zh":
                cands.append(f"{cand['name']}（{meta}，站号 {cand['stop_id']}）")
            else:
                cands.append(f"{cand['name']} ({meta}, stop_id: {cand['stop_id']})")
        if language == "zh":
            no_rail = "候选里没有火车站，请写城市＋车站名（勿直接选下面非火车站站号）。" if not has_rail else ""
            sentences.append(f"{label} {info['said']!r} 地名没认准（{why_text}）。{no_rail}候选：{'；'.join(cands)}")
        else:
            no_rail = "No train station is in the candidates—re-query with 'city + station name' rather than a non-rail stop below. " if not has_rail else ""
            sentences.append(f"{label.capitalize()} {info['said']!r} was not clearly identified ({why_text}). {no_rail}Candidates: {'; '.join(cands)}")
    if any_rail:
        retry = ("请改用更具体的站名（如城市＋车站名）或直接将候选里的站号（stop_id）传入 origin/destination 重查。" if language == "zh"
                 else "Re-query with a specific station name (e.g. city + station) or pass one of the candidate stop_id values directly as origin/destination.")
    else:
        retry = ("候选里没有火车站，请改用更具体的“城市＋车站名”传入 origin/destination 重查。" if language == "zh"
                 else "No train station appears in the candidates; re-query with a specific 'city + station name' as origin/destination.")
    sentences.append(retry)
    if language == "zh":
        reason = f"地名没认准：{'、'.join(named_ends)} 没对上确定站点"
    else:
        reason = f"Stop not clearly identified: {', '.join(named_ends)} did not match a single stop"
    return {
        "status": "unverified",
        "kind": "transit",
        "reason": reason,
        "ambiguous": ambiguous,
        "connections": [],
        "sentences": sentences,
        "summary": " ".join(sentences) if language != "zh" else "。".join(s.rstrip("。") for s in sentences) + "。",
        "alternative": retry,
    }


def fare_cite(evidence: dict, language: str, zone: str | None) -> dict:
    """A recorded fare's `cite` (fares.cite) and the sentence that says to copy it, before the record itself; other web
    checks get neither."""
    from tripwright import fares

    if evidence.get("type") != "fare":
        return {}
    told = "写这个价时，紧跟着照抄 cite。" if language != "en" else "When you quote this price, copy `cite` right after it."
    return dict(cite=fares.cite(evidence, language, zone), say=told)


class QueryRouter:
    def __init__(self, store: Store, *, transit: TransitProvider | None = None,
                 weather: WeatherProvider | None = None, geocode: GeocodeProvider | None = None, mode: str | None = None,
                 pages: PageReader | None = None):
        self.store = store
        self.repository = None  # set by the service when the trip lives in a Git repository: `saved` then asks its index
        # legs a host sent to links, and the nights already told, per (owner, trip_id) (2026-12-13, scoped per trip
        # 2026-12-15): a hint for this process's session only, kept 12 hours like a fare, never stored (stays.py)
        self.links_legs: dict[tuple[str, str | None], list[tuple[float, tuple]]] = {}
        # fares whose explicit full date fell inside another stored trip's range: held in memory for 12 hours so they
        # never pollute the current trip's folder, yet can be cited now and adopted when the host switches trips
        self.pending_fares: dict[str, list[tuple[float, dict]]] = {}
        self.told: dict[tuple[str, str | None], set] = {}
        # normalized in-memory cache of geocode lookups for weather/opening city names (keyed by (query, viewbox))
        self._geocode_cache: dict[tuple[str, tuple[float, float, float, float] | None], Sourced[list[Place]]] = {}
        self.mode = mode or os.environ.get("TRIPWRIGHT_PROVIDERS", "synthetic")
        if self.mode not in ("synthetic", "live"):
            raise ValueError("TRIPWRIGHT_PROVIDERS must be synthetic or live")
        if self.mode == "live":
            from tripwright.providers.nominatim import NominatimProvider

            self.transit = transit or live_transit()
            self.weather = weather or OpenMeteoProvider()
            self.geocode = geocode or NominatimProvider()
            self.pages = pages or PageReader()
        else:
            self.transit = transit or DemoTransit()
            self.weather = weather or DemoWeather()
            self.geocode = geocode or DemoGeocode()
            self.pages = pages  # synthetic: no page is fetched unless a reader is given

    def _trip_scope(self, owner: str, trip_id: str | None = None, plan: dict | None = None) -> tuple[str, str | None]:
        resolved_trip = trip_id if trip_id is not None else ((plan or {}).get("id") if isinstance(plan, dict) else None)
        return (owner, resolved_trip)

    def bind_trip(self, owner: str, trip_id: str | None) -> None:
        """Bind pre-commit unnamed session legs and told nights to the trip's first committed ID."""
        if not trip_id:
            return
        unnamed, target = (owner, None), (owner, trip_id)
        if unnamed in self.links_legs and not self.links_legs.get(target):
            self.links_legs[target] = self.links_legs.pop(unnamed)
        if unnamed in self.told and not self.told.get(target):
            self.told[target] = self.told.pop(unnamed)

    async def query(self, owner: str, kind: str, arguments: dict, plan: dict | None, *, zone: str | None = None,
                    at: str | None = None, language: str = "zh", defer_trip_mismatch: dict | None = None,
                    trip_id: str | None = None) -> dict:
        """`zone` is the trip's time zone (the service's; `arguments.timezone` overrides it); `at` is now."""
        with request_scope(client=owner):
            scope = self._trip_scope(owner, trip_id, plan)
            arguments = self._local_times(
                arguments, plan, zone,
                defer_missing_zone=(kind == "transit" and arguments.get("action") is None),
            )
            if kind == "latest_departure":
                return await self._latest(owner, arguments, plan, zone, at, language)
            if kind == "web_evidence":
                return await self._web(owner, arguments, language, zone=self._zone(arguments, plan, zone), plan=plan,
                                       defer_trip_mismatch=defer_trip_mismatch, trip_scope=scope)
            if kind == "open_places":
                return dict(self._open_places(arguments, plan, zone, at, language), offer=trip_sources(self.store, owner, plan, None, language)[1])
            if kind == "links":
                self._remember_legs(scope, arguments)
                return fare_links(arguments, language, plan, seen=self._session_legs(owner, scope), told=self._told(scope))
            return await self._query(owner, kind, arguments, plan, zone=zone, language=language)

    def _remember_legs(self, scope: tuple[str, str | None], arguments: dict):
        """Keep a links call's legs for this trip's session (before they are checked: a refused ground city is still
        where the user goes). Empty ends are skipped, and unlinked ground ends without an exact flight_places match
        stay exact-only so stays never guesses another city from their first words."""
        from tripwright import stays

        legs = [leg for leg in arguments.get("legs") or [] if isinstance(leg, dict)]
        kept = [(stamp, leg) for stamp, leg in self.links_legs.get(scope, []) if time.time() - stamp < 12 * 3600]
        for leg in legs:
            origin, destination = str(leg.get("from") or ""), str(leg.get("to") or "")
            if not origin.strip() or not destination.strip():
                continue
            way = leg_by(leg.get("by", "air"))
            if way == "ground":
                origin, destination = stays.ground_leg_end(origin), stays.ground_leg_end(destination)
            new = (origin, destination, str(leg.get("date") or ""), way) + ((str(leg["arrive"]),) if leg.get("arrive") else ())
            if len(new) > 4:  # the same leg declared again: the arrive sent last counts (2026-12-15 review)
                kept = [(stamp, old) for stamp, old in kept if not (len(old) > 4 and old != new and stays.same_leg(old, new))]
            kept.append((time.time(), new))
        self.links_legs[scope] = kept

    def _session_legs(self, owner: str, scope: tuple[str, str | None] | None = None) -> list[tuple]:
        """The legs this trip's session has shown: those sent to links in the last 12 hours for this trip, and those
        the current fare records' claims describe (stays.claim_leg)."""
        bucket = scope if scope is not None else (owner, None)
        legs = [leg for stamp, leg in self.links_legs.get(bucket, []) if time.time() - stamp < 12 * 3600]
        legs += [leg for _, leg in self._fare_claims(owner) if leg]
        return list(dict.fromkeys(legs))

    def _pending_fares(self, owner: str) -> list[dict]:
        """Unexpired session fares held off the current trip because their full date fell in another trip."""
        now_ts = time.time()
        with self.store.lock:
            kept = [(stamp, record) for stamp, record in self.pending_fares.get(owner, []) if now_ts - stamp < 12 * 3600]
            self.pending_fares[owner] = kept
            return [record for _, record in kept]

    def matching_pending_fares(self, owner: str, predicate) -> list[dict]:
        """Return unexpired pending fares for `owner` matching `predicate(record)` without mutating the queue."""
        now_ts = time.time()
        with self.store.lock:
            return [record for stamp, record in self.pending_fares.get(owner, [])
                    if now_ts - stamp < 12 * 3600 and predicate(record)]

    def drop_pending_fares(self, owner: str, record_ids: set[str]) -> None:
        """Drop expired entries and any pending fares in `record_ids` after their adoption transaction commits."""
        now_ts = time.time()
        with self.store.lock:
            kept = [(stamp, record) for stamp, record in self.pending_fares.get(owner, [])
                    if now_ts - stamp < 12 * 3600 and record["id"] not in record_ids]
            self.pending_fares[owner] = kept

    def _fare_records(self, owner: str) -> list[dict]:
        """Current, unexpired fare evidence records for `owner`."""
        records = []
        for record in self.store.all("evidence", owner):
            if record.get("type") != "fare" or record.get("expired"):
                continue
            if record.get("valid_until") and aware(record["valid_until"]) <= clock():
                continue  # the service's clock: a replay pins it to the question's time
            records.append(record)
        return records

    def _fare_claims(self, owner: str) -> list[tuple[str, tuple | None]]:
        """Each current fare record's claim with the leg it names (stays.claim_leg; None for a room)."""
        from tripwright import stays

        claims = []
        for record in self._fare_records(owner):
            today = aware(record["fetched_at"]).date() if record.get("fetched_at") else clock().date()
            leg = None if record.get("place") else stays.claim_leg(
                record.get("claim"), today, date=record.get("date"),
                origin=record.get("from"), destination=record.get("to"),
            )
            claims.append((str(record.get("claim") or ""), leg))
        return claims

    def _priced(self, owner: str) -> list[tuple[str, str | None]]:
        """Recorded room fares as `(checkin_date, place_or_None)`: structured `place`+`date` clears only that city on
        that night; unstructured room fares without `place` keep the existing day-only fallback."""
        from tripwright import stays

        priced: list[tuple[str, str | None]] = []
        now_day = clock().date()
        for record in self._fare_records(owner):
            place = record.get("place")
            fare_date = record.get("date")
            claim = str(record.get("claim") or "")
            if place:
                from tripwright.render import links
                try:
                    links.fare_place(place)
                    priced_place = place
                except ValueError:
                    priced_place = stays.unmatched_end(place)
                if fare_date:
                    priced.append((fare_date, priced_place))
                else:
                    found = stays.first_date(claim, now_day)
                    if found is not None:
                        priced.append((found.isoformat(), priced_place))
                continue
            if record.get("from") and record.get("to"):
                continue
            today = aware(record["fetched_at"]).date() if record.get("fetched_at") else now_day
            if stays.claim_leg(claim, today, date=fare_date):
                continue
            if fare_date:
                if stays.ROOM.search(claim):
                    priced.append((fare_date, None))
            elif day := stays.room_day(claim, now_day):
                priced.append((day, None))
        return priced

    def _told(self, scope: tuple[str, str | None]) -> set:
        return self.told.setdefault(scope, set())

    def _zone(self, arguments: dict, plan: dict | None, zone: str | None) -> str | None:
        return arguments.get("timezone") or (plan or {}).get("timezone") or zone

    def _local_times(self, arguments: dict, plan: dict | None, zone: str | None, *,
                     defer_missing_zone: bool = False) -> dict:
        """Give naive ISO date-times the query's zone; clock-only and already aware values stay untouched."""
        keys = ("when", "by", "board_at", "after", "until", "at", "external_deadline")
        naive = _naive_iso_keys(arguments, keys)
        if not naive:
            return dict(arguments)
        name = self._zone(arguments, plan, zone)
        if not name:
            if defer_missing_zone:
                return dict(arguments)
            raise ValueError(
                f"Invalid query arguments: arguments.{naive[0]} needs a timezone: include a timezone offset "
                f"(e.g. {_OFFSET_EXAMPLE}) or pass arguments.timezone"
            )
        return _localize_keys(arguments, keys, name)

    async def _latest(self, owner: str, arguments: dict, plan: dict | None, zone: str | None, at: str | None, language: str,
                      *, compare: bool = True) -> dict:
        """The latest departure for a deadline: a hard node (`anchor_id`; its fields say whether it is a boarding time or
        a time to be there), `by` or `board_at`. Without any of them, tonight's last connection (A10). `compare=False`
        skips the routes to compare (a hard node behind a last-connection answer)."""
        name = self._zone(arguments, plan, zone)
        if not name:
            raise ValueError("latest_departure needs the trip's time zone: commit a plan or pass arguments.timezone")
        tz = ZoneInfo(name)
        if not any(arguments.get(key) for key in ("anchor_id", "by", "board_at")):
            return await self._last_connection(owner, arguments, plan, tz, at, language)
        target = deadline_target(plan, arguments, tz)
        asked = arguments["destination"]
        if target["board_place"]:
            # a boarding node is caught at its place (A10): search there, as board_at does, whatever destination was named
            arguments = dict(arguments, destination=target["board_place"])
        now_at = aware(at) if at else clock()
        start = moment(arguments["after"], arguments.get("date"), tz, "after") if arguments.get("after") else \
            max(now_at, target["plan_by"] - LOOKBACK)
        bound = target["limit"] or target["plan_by"]
        shown_target = dict(anchor_id=target["anchor_id"], date=target["date"], text=target["text"], deadline=target["deadline"],
                            meaning=target["meaning"],
                            time=views.clock(target["at"], tz), at=views.stamp(target["at"], tz), buffer_minutes=target["buffer_minutes"],
                            plan_by=views.clock(target["plan_by"], tz), plan_by_at=views.stamp(target["plan_by"], tz),
                            limit=views.clock(target["limit"], tz) if target["limit"] else None,
                            limit_at=views.stamp(target["limit"], tz) if target["limit"] else None, limit_from=target["limit_from"],
                            **(dict(board_place=place_label(plan, target["board_place"]), line=target["line"],
                                    toward=place_label(plan, target["toward"])) if target["board_place"] else {}))
        if start >= bound:
            return dict(status="unverified", kind="latest_departure", timezone=name, target=shown_target,
                        reason=("目标时刻已过，或 after 晚于目标" if language == "zh" else "The target time has passed, or after is later than the target"),
                        consequence="No departure can reach this target.", alternative="Ask what the user does now; check the next option by hand.")
        origin, destination = await self._where(plan, arguments, "origin"), await self._where(plan, arguments, "destination")
        resolved = {end: dict(said=arguments[end], place=(match_place(plan, arguments[end]) or {}).get("id"), looked_up=where)
                    for end, where in (("origin", origin), ("destination", destination))}
        if asked != arguments["destination"]:
            resolved["destination"].update(said=asked, boarding=True)
        extra = {"timezone_name": name} if isinstance(self.transit, LIVE) else {}
        try:
            found, sources = await self._pages(origin, destination, start, bound, extra)
            self._boarding_or_deadline(arguments, target, found, tz)
            candidates = await self._candidates(plan, arguments, found, target, start, bound, extra, sources) if compare else []
        except ProviderUnavailable as error:
            return dict(status="unverified", kind="latest_departure", timezone=name, target=shown_target, provider=error.provider,
                        reason=error.reason, retryable=error.retryable, consequence="The latest departure could not be computed.",
                        **lookup_failed("unavailable", language))
        result = dict(kind="latest_departure", timezone=name, target=shown_target, resolved=resolved,
                      **latest_choice(found, target, start, tz, language))
        tickets = stored_tickets(plan, target["date"], language)
        result["candidates"] = candidate_views(candidates, result["primary"], target, tz, language, bool(tickets))
        meta = self._meta(sources[:1] and sources[0], sources)
        notes = self._coverage(meta, language)
        region = feed_region(self._feeds(meta))
        result["searched"] = searched(meta)
        if not found and any(note["kind"] in ("not_yet", "too_old") for note in notes):
            result["window"]["text"] = next(note["text"] for note in notes if note["kind"] in ("not_yet", "too_old"))
        result["coverage"] = notes
        stop = shown_target.get("board_place") or (end_name(plan, arguments["destination"], meta.get("destination"))
                                                   if target["meaning"] == "boarding_time" else None)
        told = latest_sentences(result, target, found, start, tz, language, stop=stop,
                                closes=origin_closes(plan, arguments["origin"], start, tz))
        result["sentences"] = head_sentences(meta, notes, language) + told + ([tickets["text"]] if tickets else [])
        result["tickets"] = tickets
        result["first_line"] = told[0] if told else None
        reports, result["offer"] = trip_sources(self.store, owner, plan, region, language)
        result["how_to_check"] = how_to_check(result["primary"] or (result["later"] or [None])[0],
                                              (end_name(plan, arguments["origin"], meta.get("origin")),
                                               end_name(plan, arguments["destination"], meta.get("destination"))), region, notes, language,
                                              reports)
        result["note"] = views.result_note(result["connections"], language)
        source = sources[0].source if sources else "unknown"
        expiring = [sourced.valid_until for sourced in sources if sourced.valid_until is not None]
        synthetic_data = source.startswith("demo:")
        stale = any(sourced.stale for sourced in sources)
        result["summary"] = latest_summary(result, tz, language)
        if synthetic_data:
            demo_marked(result, language)
        frame = frame_of(target["meaning"], [result["primary"], *result["later"], *result["candidates"]], result["first_line"],
                         arguments, targets=[shown_target["time"], shown_target["plan_by"]])
        evidence = dict(id=identifier("EV"), kind="latest_departure", source=source,
                        fetched_at=min(sourced.fetched_at for sourced in sources).isoformat(),
                        valid_until=min(expiring).isoformat() if expiring else None, stale=stale,
                        notes=list(dict.fromkeys(note for sourced in sources for note in sourced.notes)),
                        date=target["date"], place_id=None, facts=[], synthetic=synthetic_data,
                        question=dict(origin=arguments["origin"], destination=asked,
                                      **{key: arguments[key] for key in ("anchor_id", "by", "board_at", "deadline", "external_deadline", "after") if key in arguments}),
                        value={**{key: result[key] for key in ("target", "primary", "later", "fallback", "fallback_note", "window", "candidates")},
                               "departures": departure_rows(found, tz, bound), "frame": frame},
                        coverage=notes, sentences=result["sentences"])
        self.store.put("evidence", owner, evidence, insert=True)
        uncovered = not found and any(note["kind"] in ("not_yet", "too_old") for note in notes)
        result.update(status="unverified" if synthetic_data or stale or uncovered else "sourced", evidence=evidence)
        if synthetic_data or stale:
            result.update(reason="Synthetic or stale timetable data; it cannot be called checked.")
        elif uncovered:
            result.update(reason=result["window"]["text"])
        return result if arguments.get("detail") == "full" else compact_latest(result)

    async def _last_connection(self, owner: str, arguments: dict, plan: dict | None, tz: ZoneInfo, at: str | None,
                               language: str) -> dict:
        """latest_departure without a deadline (A10, D-67): the frame of “最晚几点出发去 X” is the server's, not the
        host's. Every departure from now (at most LAST_SPAN before tonight's end) up to tonight's end (`until`, default
        the next SERVICE_END) is searched continuously, paged as transit's until (A9) within the daily budget. Returns
        tonight's last connection with when to leave the origin (changes included), how far the search went, and the
        plan's next hard node at the destination with its own latest departure; with none, no deadline is made up.

        A16 (quality judge 8): from this question's next step when its turn names one (packs.next_step: the user goes
        to eat or to an event first, and asked from where they are to where the question goes), and never a time to
        leave an origin later than it closes (leave_words)."""
        from tripwright.packs import next_step

        said, name = LAST_SAY.get(language, LAST_SAY["en"]), tz.key
        now_at = aware(at) if at else clock()
        asked = arguments["origin"]
        step = next_step(self.store, owner, plan, asked, arguments["destination"], now_at)
        if step:
            arguments = dict(arguments, origin=step["place"])
        after = moment(arguments["after"], arguments.get("date"), tz, "after") if arguments.get("after") else None
        until = tonight_end(arguments, after or now_at, tz)
        start = after or max(now_at, until - LAST_SPAN)
        shown_target = dict(meaning="last_connection", deadline=None, anchor_id=None, date=until.astimezone(tz).date().isoformat(),
                            time=views.clock(until, tz), until=views.clock(until, tz), until_at=views.stamp(until, tz),
                            plan_by=None, limit=None)
        origin, destination = await self._where(plan, arguments, "origin"), await self._where(plan, arguments, "destination")
        resolved = {end: dict(said=arguments[end], place=(match_place(plan, arguments[end]) or {}).get("id"), looked_up=where)
                    for end, where in (("origin", origin), ("destination", destination))}
        if step:
            resolved["origin"].update(said=asked, next_step=step)
        extra = {"timezone_name": name} if isinstance(self.transit, LIVE) else {}
        try:
            found, sources, limited = await self._window(origin, destination, start, until, extra, pages=LAST_PAGES)
        except ProviderUnavailable as error:
            return dict(status="unverified", kind="latest_departure", timezone=name, target=shown_target,
                        provider=error.provider, reason=error.reason, retryable=error.retryable,
                        consequence="Tonight's last connection could not be looked up.", **lookup_failed("unavailable", language))
        span = window_until(found, start, until, limited, len(sources), tz, language)
        if not span["covered"] and not limited and found and len(sources) >= LAST_PAGES:
            reached = views.clock(max(itinerary.depart for itinerary in found), tz)
            span["text"] = (f"只查到 {reached} 出发的车，之后的没查" if language == "zh"
                            else f"Searched only up to the {reached} departure; nothing after it")
        usable = sorted((itinerary for itinerary in found if not cancelled(itinerary)), key=lambda itinerary: itinerary.depart)
        tonight = [itinerary for itinerary in usable if itinerary.depart <= until]
        latest = max(tonight, key=lambda itinerary: (itinerary.depart, -itinerary.arrive.timestamp()), default=None)
        following = next((itinerary for itinerary in usable if itinerary.depart > until), None)
        night_break = bool(span["covered"] and latest and following and following.depart - latest.depart >= NIGHT_GAP)
        series = [itinerary for itinerary in tonight if by_ride(itinerary)] + ([following] if following else [])
        hole = max(((before, after) for before, after in zip(series, series[1:]) if after.depart - before.depart > SERVICE_HOLE),
                   key=lambda pair: pair[1].depart - pair[0].depart, default=None)
        all_night = bool(latest and span["covered"] and following and not night_break and hole is None)
        gap = hole if latest and span["covered"] and following and not night_break else None
        tickets = stored_tickets(plan, start.astimezone(tz).date().isoformat(), language)
        closes = origin_closes(plan, arguments["origin"], start, tz)

        def view(itinerary):
            shown = views.connection_view(itinerary, tz, language)
            return dict(shown, ticket=ticket(shown, language, bool(tickets)))

        last = view(latest) if latest else None
        regular = None
        if night_break and last["ticket"]["need"] == "extra":
            plain = [itinerary for itinerary in tonight if ticket(views.connection_view(itinerary, tz, language), language)["need"] != "extra"]
            regular = view(max(plain, key=lambda itinerary: itinerary.depart)) if plain else None
        # services run through the night (night buses), or the last one is no train: also the last train (A10, real data:
        # Wien Hbf → airport, REX until 00:53, airport buses all night)
        trains = [itinerary for itinerary in tonight if arrives_by_rail(itinerary)]
        rail_last = max(trains, key=lambda itinerary: itinerary.depart) if trains and span["covered"] else None
        rail = view(rail_last) if rail_last is not None and rail_last is not latest and (regular is None or
                                                                                       rail_last.depart != aware(regular["leave_at"])) else None
        nxt = view(following) if following else None
        # the connection the first line recommends (A11 D): the last train it names while services run all night, the
        # next one when it names none; else the last one (without an extra ticket). how_to_check points there, never at
        # the night's last bus (replay: the link opened 03:03 while the answer took the 00:53 REX)
        if last and span["covered"] and nxt and not night_break:
            main = rail or (view(tonight[0]) if tonight else last)
        else:
            main = regular or last
        # the next one after tonight's end by when to leave, not by its first ride (A16: “下一班 凌晨 03:16 U6 开”)
        next_text = day_word(aware(nxt["leave_at"]), start, tz, language) + leave_words(nxt, closes, tz, language) if nxt else None

        def told(entry, latest_words=False):
            text = connection_sentence(entry, language, closes, tz, latest=latest_words)
            return text + (f"（{entry['ticket']['why']}）" if language == "zh" else f" ({entry['ticket']['why']})") \
                if entry["ticket"]["need"] == "extra" else text

        meta = self._meta(sources[:1] and sources[0], sources)
        notes = self._coverage(meta, language)
        region = feed_region(self._feeds(meta))
        if not found and any(note["kind"] in ("not_yet", "too_old") for note in notes):
            span["text"] = next(note["text"] for note in notes if note["kind"] in ("not_yet", "too_old"))
        # nobody stays the night where a meal or an event is: no “明早直接从 X 去” from a next step (A16)
        hard = await self._node_latest(owner, arguments, plan, node_after(plan, arguments["destination"], start), tz, start, at, language,
                                       morning=not step)
        rail_board = f"{train_ride(rail)['depart']} {train_ride(rail)['line'] or ''}".strip() if rail else None
        gap_before = gap_after = gap_last = None
        gap_rail = bool(gap and rail_last is not None and gap[0] is rail_last)
        if gap:
            gap_last, gap_after = view(gap[0]), view(gap[1])
            gap_before = said["gap_rail" if gap_rail else "gap_last"].format(
                board=f"{train_ride(gap_last)['depart']} {train_ride(gap_last)['line'] or ''}".strip(),
                leave=leave_words(gap_last, closes, tz, language, latest=True, named=True, way=not gap_rail))
        reports, offer = trip_sources(self.store, owner, plan, region, language)
        ends = (end_name(plan, arguments["origin"], meta.get("origin")), end_name(plan, arguments["destination"], meta.get("destination")))
        checking = how_to_check(main, ends, region, notes, language, reports)
        rides = plan_rides(plan, arguments["destination"], found, start, until, tz, language, (checking or {}).get("app"), closes,
                           origin=arguments["origin"])
        # A14 (quality judge 7, 3 of 3 runs): “怎么查” searched the night's last train while the answer's first choice was the
        # plan's 22:42. The plan's own train, when this lookup has it, is the one to check; the last one gets its own line.
        planned = next((ride["itinerary"] for ride in rides if ride["itinerary"] is not None and ride["itinerary"].depart >= start), None)
        if planned is not None:
            main = view(planned)
            checking = how_to_check(main, ends, region, notes, language, reports)
            fallback = rail or last
            missed = how_to_check(fallback, ends, region, notes, language, reports) if fallback and fallback["leave"] != main["leave"] else None
            if checking and missed:
                checking = dict(checking, text=checking["text"] + "\n" + HOW.get(language, HOW["en"])["missed"].format(
                    app=missed["app"] + (" " if language == "zh" and missed["app"][-1].isascii() else ""), query=missed["search"],
                    clock=missed["clock"]), last=dict(search=missed["search"], clock=missed["clock"], link=missed["link"]))
        rides = [{key: value for key, value in ride.items() if key not in ("itinerary", "way")} for ride in rides]
        lines = []
        if last and night_break:
            lines.append(said["last"].format(sentence=told(last, True)) + said["next"].format(next=next_text))
            if regular:
                lines.append(said["regular"].format(sentence=told(regular, True)))
        elif gap:
            # 11-04: services stop for a while before tonight's end: the last one before the gap and the first after it
            lines.append(said["gap"].format(destination=arrival_name(plan, arguments["destination"], meta.get("destination"), last, language),
                                            before=gap_before, when=day_word(aware(gap_after["leave_at"]), start, tz, language),
                                            after=leave_words(gap_after, closes, tz, language), lines=ride_chain(gap_after, language),
                                            reach=gap_after["reach"]))
        elif last and span["covered"] and nxt:
            # services run on past tonight's end (A10 replay): no hurry is the answer, with the last train; the next time
            # to keep has a line of its own (A16), never “03:00 前最后开的是 02:43” as the first line
            lines.append(said["all_night"].format(destination=arrival_name(plan, arguments["destination"], meta.get("destination"), last, language))
                         + (said["all_night_rail"].format(board=rail_board, leave=leave_words(rail, closes, tz, language, latest=True, named=True))
                            if rail else ""))
        if rail and span["covered"]:
            # all night (or the gap's last one is the train), the first line named the last train already: this line says
            # how to take it (A12, said once)
            lines.append(said["rail_how"].format(sentence=told(rail)) if all_night or gap_rail else
                         said["rail"].format(board=rail_board, sentence=told(rail, True)))
        if last and span["covered"] and nxt and not night_break:
            lines.append(said["through"].format(until=views.clock(until, tz), sentence=told(last), next=next_text))
        if last and not span["covered"]:
            lines.append(said["partial"].format(sentence=told(last)))
        if step and lines:
            lines.insert(1, said["step"].format(name=step["name"], said=step["said"]))
        # a search that covered tonight is said by the lines above (“夜里一直有车”, “03:00 前最后开的是”); only a limit is
        # its own line (A16: “从 21:53 到 03:00 连续查全，24 班” was the lookup's words)
        shown_span = not span["covered"] or not lines
        if shown_span:
            lines.append(span["text"])
        lines += [ride["sentence"] for ride in rides]  # the plan's own train: in these results or not (a12b)
        node_line = []
        if hard:
            node_lines = hard.pop("lines")
            node_line = node_lines[:1]
            lines += node_lines
        elif match_place(plan, arguments["destination"]):
            lines.append(said["no_node"].format(destination=end_name(plan, arguments["destination"], None)))
        connections = [view(itinerary) for itinerary in sorted(found, key=lambda itinerary: itinerary.depart)]
        result = dict(kind="latest_departure", timezone=name, target=shown_target, resolved=resolved,
                      first_line=lines[0], sentences=head_sentences(meta, notes, language) + lines + ([tickets["text"]] if tickets else []),
                      summary=("；" if language == "zh" else "; ").join(dict.fromkeys(lines[:1] + ([span["text"]] if shown_span else []) + node_line)),
                      last=last, last_without_extra_ticket=regular, last_train=rail, next_after=nxt, tonight_ends_after_last=night_break,
                      window=dict(span, covers_target=span["covered"], target=views.stamp(until, tz)), hard_node=hard,
                      coverage=notes, offer=offer, searched=searched(meta), note=views.result_note(connections, language),
                      tickets=tickets, plan_rides=rides, how_to_check=checking, connections=connections,
                      origin_closes=views.clock(closes, tz) if closes else None)
        source = sources[0].source if sources else "unknown"
        synthetic_data, stale = source.startswith("demo:"), any(sourced.stale for sourced in sources)
        if synthetic_data:
            demo_marked(result, language)
        backed = [entry for entry in (last, regular) if entry] if night_break else []
        backed += [rail] if rail else []
        frame = frame_of("last_connection", [last, regular, rail, gap_last, gap_after], result["first_line"], arguments,
                         last=[time for entry in backed for time in (entry["leave"], (entry["boards"] or {}).get("time")) if time]
                         + ([train_ride(rail)["depart"]] if rail else []))
        # what a later turn may quote from this lookup (A12: the first part of the next question, marked “查过”)
        # the connection “怎么查” searches (A14); A16: its first ride's stop
        # and time, the origin's closing with the times to leave it, the party the stored fares are for
        frame["main"] = sorted({time for time in [main["leave"], *(leg["depart"] for leg in main["legs"] if not leg["walk"])] if time}) if main else []
        frame["main_first"] = dict(stop=first_ride(main)["from"], depart=first_ride(main)["depart"]) if main and first_ride(main) else None
        frame["closes"] = views.clock(closes, tz) if closes else None
        frame["leaves"] = sorted({views.clock(itinerary.depart, tz) for itinerary in found if itinerary.depart <= until})  # tonight's
        frame["start"] = views.clock(start, tz)
        frame["party"] = (tickets or {}).get("party")
        late = bool(closes and rail and aware(rail["leave_at"]) > closes)
        frame["told"] = dict(all_night=all_night, night_break=night_break, until=views.stamp(until, tz),
                             gap=dict(before=dict(train_ride(gap_last), rail=gap_rail,
                                                  leave=None if closes and gap[0].depart > closes else gap_last["leave"]),
                                      after=dict(train_ride(gap_after), leave=gap_after["leave"])) if gap else None,
                             origin=resolved["origin"]["place"], destination=resolved["destination"]["place"],
                             rail=dict(train_ride(rail), leave=None if late else rail["leave"]) if rail else None,
                             last=dict(last["boards"], leave=last["leave"], lines=[leg["line"] or leg["mode"] for leg in last["legs"] if not leg["walk"]],
                                       last_from=train_ride(last)["from"]) if last and night_break and last.get("boards") else None)
        expiring = [sourced.valid_until for sourced in sources if sourced.valid_until is not None]
        rows = departure_rows(found, tz, until)
        for row, itinerary in zip(rows, sorted(found, key=lambda itinerary: itinerary.depart)):
            row["in_time"] = itinerary.depart <= until  # tonight: leaving by tonight's end
        evidence = dict(id=identifier("EV"), kind="latest_departure", source=source,
                        fetched_at=min(sourced.fetched_at for sourced in sources).isoformat(),
                        valid_until=min(expiring).isoformat() if expiring else None, stale=stale,
                        notes=list(dict.fromkeys(note for sourced in sources for note in sourced.notes)),
                        date=shown_target["date"], place_id=None, facts=[], synthetic=synthetic_data,
                        question=dict(origin=arguments["origin"], destination=arguments["destination"], frame="last_connection",
                                      until=views.stamp(until, tz), **(dict(asked_origin=asked, next_step=step) if step else {})),
                        value=dict(target=shown_target, primary=last, later=[], fallback=None, fallback_note=None,
                                   window=result["window"], departures=rows,
                                   candidates=[entry for position, entry in enumerate((regular, rail, main))
                                               if entry and entry is not last and entry not in (regular, rail, main)[:position]],
                                   frame=frame),
                        coverage=notes, sentences=result["sentences"])
        self.store.put("evidence", owner, evidence, insert=True)
        uncovered = not found and any(note["kind"] in ("not_yet", "too_old") for note in notes)
        result.update(status="unverified" if synthetic_data or stale or uncovered else "sourced", evidence=evidence)
        if synthetic_data or stale:
            result.update(reason="Synthetic or stale timetable data; it cannot be called checked.")
        elif uncovered or not span["covered"]:
            result.update(reason=span["text"])
        if arguments.get("detail") == "full":
            return result
        shown = {key: value for key, value in result.items() if key not in ("connections", "evidence")}
        shown.update(last=compact_connection(last) and dict(compact_connection(last), ticket=last["ticket"]),
                     last_without_extra_ticket=regular and dict(compact_connection(regular), ticket=regular["ticket"]),
                     last_train=rail and dict(compact_connection(rail), ticket=rail["ticket"]),
                     next_after=compact_connection(nxt), connections_count=len(connections), detail="compact",
                     evidence={key: evidence[key] for key in ("id", "kind", "source", "fetched_at", "valid_until", "stale", "synthetic")})
        if result.get("how_to_check"):
            shown["how_to_check"] = {key: result["how_to_check"][key] for key in ("what", "text", "link", "last") if key in result["how_to_check"]}
        return shown

    async def _node_latest(self, owner: str, arguments: dict, plan: dict | None, node, tz: ZoneInfo, now_at: datetime,
                           at: str | None, language: str, *, morning: bool = True) -> dict | None:
        """The destination's next hard node (node_after) behind a last-connection answer: what it is, the external
        deadline behind a plan target, its own latest departure from the origin (a latest_departure lookup of its own,
        without routes to compare; not with `morning` false) and the sentences that say them, one thing a line (A16):
        the time to be there, the plan's own margin apart, then the morning's latest departure."""
        if node is None:
            return None
        from tripwright.packs import last_check

        said = LAST_SAY.get(language, LAST_SAY["en"])
        day, anchor, instant = node
        # A14 (quality judge 7): the plan's own margin (“05:45 前到证件柜台排队最稳”) got its own “要 05:45 前到，最晚 05:12
        # 出门”, read as having to be at the airport by then. A plan target says it is the plan's margin; the latest time to
        # leave is the one for the operator's deadline behind it, the time one must be there; none without one.
        _, behind = external_after(plan, {}, instant, anchor, tz) if anchor.get("deadline") == "plan" else (None, None)
        linked = next(((day_of, entry, moment_at) for day_of, entry, moment_at in anchors(plan) if entry["id"] == behind), None)
        external = linked[1:] if linked else None
        keep = (behind, linked[0]) if linked else (anchor["id"], day) if anchor.get("deadline") != "plan" else None
        try:
            found = await self._latest(owner, dict(origin=arguments["origin"], destination=arguments["destination"],
                                                   anchor_id=keep[0], date=keep[1], detail="full"), plan, tz.key, at, language,
                                       compare=False) if keep and morning else {}
        except ValueError:
            found = {}
        target = found.get("target") or {}
        # a time no source checked is quoted as archive (A11: “07:05 证件柜台关” written as a fact), the plan's own target not
        checked = last_check(self.store, owner, anchor.get("evidence_ids", []))
        deadline = anchor.get("deadline") or ("external" if checked else "unmarked")
        when, time, text = day_word(instant, now_at, tz, language), views.clock(instant, tz), own_words(anchor.get("text"), language)

        def keep_line(entry: dict, moment_at: datetime, sourced) -> str:
            words = said["node_external"].format(when=day_word(moment_at, now_at, tz, language), time=views.clock(moment_at, tz),
                                                 text=own_words(entry.get("text"), language))
            return said["node"].format(node=words if sourced else marked(words, said["unchecked"], language))

        if deadline == "plan":
            lines = ([keep_line(external[0], external[1], last_check(self.store, owner, external[0].get("evidence_ids", [])))]
                     if external else []) + [margin_text(anchor.get("text"), when, time, language)]
        else:
            lines = [keep_line(anchor, instant, checked)]
        first = found.get("first_line")
        if first and found.get("primary"):
            origin = end_name(plan, arguments["origin"], None) or ("起点" if language == "zh" else "the start")
            when = day_word(external[1], now_at, tz, language) if external else when
            lines.append(said["node_latest"].format(when=when.strip() if language == "zh" else when, origin=origin, sentence=first,
                                                    destination=end_name(plan, arguments["destination"], None) or arguments["destination"]))
        primary = found.get("primary") or {}
        return dict(anchor_id=anchor["id"], date=day, time=time, text=text, deadline=deadline,
                    external=dict(anchor_id=external[0]["id"], time=views.clock(external[1], tz), text=own_words(external[0].get("text"), language))
                    if external else None,
                    latest=dict(leave=primary.get("leave"), board=(primary.get("boards") or {}).get("time"), first_line=first,
                                status=found.get("status"), window=(found.get("window") or {}).get("text"),
                                # what the node's own evidence holds, for a check that sees only this result (a replay)
                                covers_target=bool((found.get("window") or {}).get("covers_target")),
                                target={key: target.get(key) for key in ("time", "plan_by", "limit")},
                                connection=compact_connection(found["primary"]) if found.get("primary") else None) if found else None,
                    lines=lines)

    async def _where(self, plan: dict | None, arguments: dict, end: str) -> str:
        """Where to look up a lookup's end: a trip place by its stored stop or coordinates (place_location), never by its
        name. A name the trip does not store is resolved by the provider first, and refused when it lands more than
        FAR_KM from every place of this trip (A11 replay: a climbing gym's name → Hannover Ahlem, a route via
        Cologne and Munich), never used silently."""
        value = arguments[end]
        where = place_location(plan, value)
        resolve = getattr(self.transit, "resolve", None)
        region = [tuple(place["coords"]) for place in (plan or {}).get("places", []) if place.get("coords")]
        if where != value or coordinates(plan, value) is not None or (re.search(r"[:_]", value) and " " not in value) \
                or not region or resolve is None:
            return where
        try:
            found = (await resolve(value)).value
        except ProviderUnavailable:
            return where  # the search says why
        if found.get("lat") is None:
            return where
        away = min(kilometres((found["lat"], found["lon"]), place) for place in region)
        if away > FAR_KM:
            raise ValueError(f"Invalid query arguments: arguments.{end} {value!r} is no place of this trip and was looked up by "
                             f"name as {found.get('label')!r} ({found['lat']:.4f},{found['lon']:.4f}), {away:.0f} km from the "
                             f"nearest place of this trip, so it is not used. Send the trip's place ID, or the coordinates "
                             f"\"lat,lon\" or stop ID of where you mean.")
        return where

    def _meta(self, first, sources: list[Sourced]) -> dict:
        """The question as the transit provider answered it (its first lookup's ends), with every day searched and every
        stop passed (A8). {} for a provider that does not say."""
        meta = dict(getattr(first, "meta", None) or {}) if first else {}
        if meta:
            meta["days"] = sorted({day for sourced in sources for day in (getattr(sourced, "meta", None) or {}).get("days", [])})
            meta["stops"] = sorted({stop for sourced in sources for stop in (getattr(sourced, "meta", None) or {}).get("stops", [])})
        return meta

    def _coverage(self, meta: dict, language: str) -> list[dict]:
        assess = getattr(self.transit, "coverage", None)
        return assess(meta, language) if meta and assess else []

    def _feeds(self, meta: dict) -> set[str]:
        files = getattr(self.transit, "feed_lists", None)
        return files(meta) if meta and files else set()

    async def _pages(self, origin: str, destination: str, start: datetime, bound: datetime, extra: dict) -> tuple[list[Itinerary], list[Sourced]]:
        """Departures from `start`, searched on from the last one found until the results pass `bound` (A5)."""
        found, seen, sources, when = [], set(), [], start
        for _ in range(PAGES):
            sourced = await self.transit.plan(origin, destination, when, limit=8, **extra)
            sources.append(sourced)
            new = []
            for itinerary in sourced.value:
                key = (itinerary.depart.timestamp(), itinerary.arrive.timestamp(), tuple(leg.line for leg in itinerary.legs))
                if itinerary.depart >= start and key not in seen:
                    seen.add(key)
                    new.append(itinerary)
            found += new
            if not new or covers(found, bound, start):
                break
            when = max(itinerary.depart for itinerary in found) + timedelta(minutes=1)
        return found, sources

    def _boarding_or_deadline(self, arguments: dict, target: dict, found: list[Itinerary], tz: ZoneInfo) -> None:
        """A9, D-64: `by` is an arrival deadline at the destination, never a vehicle's boarding time on the way. When
        nothing arrives by it but a found connection boards within two minutes of it, the host took a boarding time
        for the deadline: refuse with the fix (board_at, or the real deadline)."""
        if not arguments.get("by") or not found:
            return
        if any(itinerary.arrive <= target["plan_by"] and not cancelled(itinerary) for itinerary in found):
            return
        for itinerary in found:
            for leg in itinerary.legs:
                if leg.mode == "walk" or abs((leg.depart - target["plan_by"]).total_seconds()) > 120:
                    continue
                clock = views.clock(leg.depart, tz)
                raise ValueError(
                    f"Invalid query arguments: arguments.by is the deadline to BE AT {arguments['destination']}, not a "
                    f"boarding time on the way: nothing reaches it by {views.clock(target['plan_by'], tz)}, but a "
                    f"vehicle boards at {leg.origin} at {clock}. To catch that one: board_at=\"{clock}\" with "
                    f"destination=\"{leg.origin}\". To keep an arrival deadline: pass the time to be at "
                    f"{arguments['destination']} (or answer honestly that nothing makes it).")

    async def _window(self, origin: str, destination: str, start: datetime, until: datetime, extra: dict,
                      pages: int = PAGES) -> tuple[list[Itinerary], list[Sourced], str | None]:
        """Every departure from `start` up to `until` (A9, D-64): page on from the last one found (each page is one
        route search of the daily budget) until the results pass `until`, a page finds nothing new, or the budget says
        stop — then `limited` holds the reason and the answer says how far it reached. At most `pages` searches."""
        found, seen, sources, when, limited = [], set(), [], start, None
        for _ in range(pages):
            try:
                sourced = await self.transit.plan(origin, destination, when, limit=8, **extra)
            except ProviderUnavailable as error:
                if not found:
                    raise
                limited = error.reason
                break
            sources.append(sourced)
            new = []
            for itinerary in sourced.value:
                key = (itinerary.depart.timestamp(), itinerary.arrive.timestamp(), tuple(leg.line for leg in itinerary.legs))
                if itinerary.depart >= start and key not in seen:
                    seen.add(key)
                    new.append(itinerary)
            found += new
            if (found and max(itinerary.depart for itinerary in found) >= until) or not new:
                break
            when = max(itinerary.depart for itinerary in found) + timedelta(minutes=1)
        return found, sources, limited

    async def _candidates(self, plan, arguments, found, target, start, bound, extra, sources) -> list[tuple[str, dict, Itinerary]]:
        """Routes to compare with the first choice (A7): by train from each of the trip's stations toward the
        destination (the latest train that reaches the plan target, else the limit, and the latest connection to the
        station that catches it), and the fastest connection that reaches the plan target (else the limit; of equal
        ones the latest). `sources` gains their lookups."""
        routes = []
        usable = [itinerary for itinerary in found if not cancelled(itinerary)]
        usable = [itinerary for itinerary in usable if itinerary.arrive <= target["plan_by"]] or \
            [itinerary for itinerary in usable if itinerary.arrive <= bound]
        if usable:
            routes.append(("fastest", {}, min(usable, key=lambda itinerary: (itinerary.arrive - itinerary.depart, -itinerary.depart.timestamp()))))
        origin, destination = arguments["origin"], arguments["destination"]
        for station in stations(plan, origin, destination):
            where = location_of(station)
            trains, more = await self._pages(where, place_location(plan, destination), start, bound, extra)
            sources += more
            trains = [itinerary for itinerary in trains if by_rail(itinerary) and not cancelled(itinerary)]
            ordered = sorted([itinerary for itinerary in trains if itinerary.arrive <= target["plan_by"]] or
                             [itinerary for itinerary in trains if itinerary.arrive <= bound], key=lambda itinerary: itinerary.depart, reverse=True)
            if not ordered:
                continue
            here, there = coordinates(plan, origin), tuple(station["coords"]) if station.get("coords") else None
            if here is not None and there is not None and kilometres(here, there) < 0.3:
                routes.append(("via_station", station, ordered[0]))
                continue
            feeders, more = await self._pages(place_location(plan, origin), where, start, ordered[0].depart - TRANSFER, extra)
            sources += more
            feeders = [itinerary for itinerary in feeders if not cancelled(itinerary)]
            for train in ordered[:3]:
                catching = [itinerary for itinerary in feeders if itinerary.arrive <= train.depart - TRANSFER]
                if catching:
                    feeder = max(catching, key=lambda itinerary: (itinerary.depart, -itinerary.arrive.timestamp()))
                    routes.append(("via_station", station, Itinerary(feeder.legs + train.legs)))
                    break
        return routes

    def _open_places(self, arguments: dict, plan: dict | None, zone: str | None, at: str | None, language: str) -> dict:
        """The trip's places open at a moment (default now) within `km` (default 2) of `near`, nearest first, with when
        each closes and where its hours were read (A7); places whose hours are not stored are listed apart. `text`
        filters by words of the name, kind or notes (e.g. "restaurant")."""
        name = self._zone(arguments, plan, zone) or "UTC"
        tz = ZoneInfo(name)
        when = moment(arguments["at"], arguments.get("date"), tz, "at") if arguments.get("at") else (aware(at) if at else clock())
        here = coordinates(plan, arguments["near"])
        if here is None:
            raise ValueError(f"Invalid query arguments: arguments.near: not a place of this trip with coordinates, nor 'lat,lon', "
                             f"got {arguments['near']!r}")
        local = when.astimezone(tz)
        reach = arguments.get("km", 2)
        rows = place_rows(plan, here, local, reach, str(arguments.get("text") or "").casefold().split(), language)
        opened = [row for row in rows if row["open"] is True]
        unknown = [row for row in rows if row["open"] is None]
        moment_text = views.clock(when, tz)
        if language == "zh":
            summary = (f"{moment_text} 开着、离 {arguments['near']} {reach:g} 公里内：" + ("、".join(
                f"{row['name_local']}（{row['distance_km']:g} 公里，开到 {row['closes']}）" for row in opened) or "没有存着营业时间又开着的")
                + (f"；营业时间没存：{'、'.join(row['name_local'] for row in unknown)}" if unknown else ""))
        else:
            summary = (f"Open at {moment_text} within {reach:g} km of {arguments['near']}: " + (", ".join(
                f"{row['name_local']} ({row['distance_km']:g} km, until {row['closes']})" for row in opened) or "none with stored hours")
                + (f"; hours not stored: {', '.join(row['name_local'] for row in unknown)}" if unknown else ""))
        return dict(status="stored", kind="open_places", timezone=name, at=views.stamp(when, tz), weekday=local.isoweekday(),
                    near=dict(said=arguments["near"], place=(match_place(plan, arguments["near"]) or {}).get("id")), km=reach,
                    open=opened, closed=[{key: row[key] for key in ("id", "name_local", "distance_km", "opening_hours")} for row in rows if row["open"] is False],
                    unknown=unknown, summary=summary,
                    notice="Opening hours as the trip stores them, with where they were read; a place without stored hours is not known to be open.")

    def _saved(self, owner: str, plan: dict | None, text: str, *, zone: str | None, language: str, limit: int = 8) -> list[dict]:
        """`query(kind="saved")`'s values: the ranked hits of recall.search in the shapes hosts already read (a place
        as stored; a fact, item, web check or lookup with `found`), each with `source` and `why`."""
        from tripwright import recall

        found = recall.search(self.store, owner, plan, text, at=clock(), zone=zone, language=language, limit=limit,
                              repository=self.repository)["found"]
        return self._saved_values(owner, found)

    def _saved_ids(self, owner: str, plan: dict | None, ids: list, *, zone: str | None, language: str) -> tuple[list[dict], dict]:
        """`query(kind="saved", arguments={ids})`: the entries with these ids, whole, in the shape of a hit of `text`
        (not ranked, no `why`), at most SAVED_IDS; the response also says which ids the repository does not hold
        (`unknown`) and which it did not take for the limit (`skipped`). An id the repository does not hold but that is
        the part after the "/" of exactly one id it does (`b1031-to-hbf` for `2026-10-31/b1031-to-hbf`) is read as that
        id, and `resolved` says so ({the id asked: the id taken})."""
        from tripwright import recall

        if not isinstance(ids, list) or not all(isinstance(item, str) and item for item in ids):
            raise ValueError("Invalid query arguments: arguments.ids must be a list of the ids the catalog shows")
        wanted = list(dict.fromkeys(ids))
        taken, skipped = wanted[:SAVED_IDS], wanted[SAVED_IDS:]
        found = recall.fetch(self.store, owner, plan, taken, at=clock(), zone=zone, language=language, repository=self.repository)
        held = {hit["id"] for hit in found}
        resolved: dict[str, str] = {}
        if any(item not in held for item in taken):
            # A host that writes `b1031-to-hbf` for `2026-10-31/b1031-to-hbf` (a plan entry's id carries its day; measured
            # 2026-11-25 with Haiku playing the host: 13 short ids over 3 rounds, each the tail of exactly one id): an id the repository
            # does not hold is taken as the one id that ends with "/" and it. No other fuzzy match; none or several: unknown.
            stored = {entry["id"] for entry in recall.search(self.store, owner, plan, "", at=clock(), zone=zone, language=language,
                                                             repository=self.repository, pool=True)["pool"]["entries"]}
            for item in taken:
                tails = sorted(other for other in stored if other.endswith("/" + item)) if item not in held else []
                if len(tails) == 1:
                    resolved[item] = tails[0]
            if resolved:
                taken = list(dict.fromkeys(resolved.get(item, item) for item in taken))
                found = recall.fetch(self.store, owner, plan, taken, at=clock(), zone=zone, language=language, repository=self.repository)
                held = {hit["id"] for hit in found}
        # a row ending +n comes with the entries merged into it (`via_row` names the row); the limit counts them too
        skipped += [hit["id"] for hit in found[SAVED_IDS:]]
        found = found[:SAVED_IDS]
        return self._saved_values(owner, found), dict(unknown=[item for item in taken if item not in held],
                                                      **(dict(resolved=resolved) if resolved else {}),
                                                      **(dict(skipped=skipped) if skipped else {}))

    def _saved_list(self, owner: str, plan: dict | None, group: str, *, zone: str | None, language: str,
                    offset: int = 0) -> tuple[list[dict], dict]:
        """`query(kind="saved", arguments={list})`: the catalog rows of one group of `catalog.omitted` (`<kind>` or
        `<kind> <MM-DD>`) or of the entries a `+n` row merged (its id), newest first, EXPAND_LIMIT a page from `offset`
        (the answer says `next_offset` while more follow), each as the catalog writes it (id, kind, day, the text whole
        or cut); `ids` then fetches the ones that are needed. The whole group is paged, the rows the turn's catalog
        already listed included: a turn's catalog depends on the message (the scores), which a later query cannot
        know, so no row can be left out or marked here; the host has the catalog and skips what it has read."""
        from tripwright import catalog, recall

        if not isinstance(group, str) or not group.strip():
            raise ValueError("Invalid query arguments: arguments.list must be a group of catalog.omitted")
        entries = recall.search(self.store, owner, plan, "", at=clock(), zone=zone, language=language,
                                repository=self.repository, pool=True)["pool"]["entries"]
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValueError("Invalid query arguments: arguments.offset must be a whole number from 0")
        chosen = catalog.expand(entries, group, clock())
        rows = [dict(id=entry["id"], found=entry["found"], day=entry.get("day"), in_force=entry["in_force"], text=catalog.shown(entry))
                for entry in chosen[offset:offset + catalog.EXPAND_LIMIT]]
        more = max(0, len(chosen) - offset - len(rows))
        return rows, dict(list=group, n=len(chosen), offset=offset, **(dict(more=more, next_offset=offset + len(rows)) if more else {}))

    def _saved_values(self, owner: str, found: list[dict]) -> list[dict]:
        """The hits of recall (a search, or `fetch` by id) in the shapes hosts read."""
        values = []
        for hit in found:
            # where the entry is stored: the file, the line of its `id:` and the commit of the working tree it is in;
            # the line the match falls on (Q20, 2026-11-23: the user could not tell which source a screenshot was)
            extra = dict(source=hit["source"], why=hit["why"], in_force=hit["in_force"], path=hit.get("path"),
                         **({"via_row": hit["via"]} if hit.get("via") else {}),
                         line=hit.get("line"), commit=hit.get("commit"), snippet=hit.get("snippet"),
                         snippet_line=hit.get("snippet_line"), snippet_exact=hit.get("snippet_exact"),
                         **({"cited_as": hit["cited_as"]} if hit.get("cited_as") else {}))
            if hit["found"] == "place":
                values.append(dict(hit["value"], **extra))
            elif hit["found"] in ("fact", "item", "decision", "check"):
                table = dict(fact="facts", item="items", decision="decisions", check="pending_checks")[hit["found"]]
                record = self.store.get(table, owner, hit["id"])
                values.append(dict(found=hit["found"], id=record["id"], kind=record.get("kind"), key=record.get("key"), text=hit["text"],
                                   quote=record.get("quote"), value=record.get("value"), status=record.get("status"),
                                   nature=(record.get("source") or {}).get("nature"), **extra))
            elif hit["found"] == "web":
                values.append(dict(found="web", id=hit["id"], claim=hit["text"], quote=hit.get("quote"), url=hit.get("url"),
                                   fetched_at=hit.get("fetched_at"), valid_until=hit.get("valid_until"), expired=hit.get("expired"),
                                   counts_as_checked=hit.get("counts_as_checked", False), **extra))
            elif hit["found"] == "lookup":
                record = self.store.get("evidence", owner, hit["id"])
                values.append(dict(found="lookup", id=record["id"], kind=record["kind"], date=record.get("date"),
                                   question=record.get("question"), told=(record.get("sentences") or [])[:4] or None,
                                   value=record.get("value") if record["kind"] == "weather" else None,
                                   fetched_at=record["fetched_at"], valid_until=record.get("valid_until"), expired=hit.get("expired", False),
                                   synthetic=hit.get("synthetic", False), **extra))
            else:
                values.append(dict(found=hit["found"], id=hit["id"], text=hit["text"], **extra))
        return values

    async def _web(self, owner: str, arguments: dict, language: str, *, zone: str | None = None,
                   plan: dict | None = None, defer_trip_mismatch: dict | None = None,
                   trip_scope: tuple[str, str | None] | None = None) -> dict:
        target = arguments.get("target")
        bound_target: tuple[dict, dict, dict] | None = None
        pending_target: dict | None = None
        target_fact: str | None = None
        if target:
            target_fact = target.get("fact")
            expected_type = WEB_TARGET_TYPES.get(target_fact)
            if not expected_type or arguments["type"] != expected_type or target.get("anchor_id"):
                raise ValueError("The requested fact does not apply to this plan object")
            if arguments.get("date") and arguments["date"] != target.get("date"):
                raise ValueError("Query arguments do not match the targeted plan fact")
            if plan is None:
                if target_fact == "opening_hours" and not target.get("place_id"):
                    raise ValueError(
                        "A fact target needs a current plan or draft (or pass target.place_id to stage opening_hours ahead of propose)"
                    )
                pending_target = dict(target)
                if arguments.get("place") is not None:
                    arguments = {key: value for key, value in arguments.items() if key != "place"}
            else:
                try:
                    day, _subject, node, _origin, _destination = locate(plan, target)
                except ValueError as error:
                    raise ValueError(NOT_IN_PLAN.format(error=error)) from None
                if target.get("place_id", node.get("place")) != node.get("place"):
                    raise ValueError("Fact target branch does not match the planned branch")
                if arguments.get("date") and arguments["date"] != day["date"]:
                    raise ValueError("Query arguments do not match the targeted plan fact")
                if arguments.get("place") is not None:
                    if not opening_hours_place_matches(arguments["place"], plan, node.get("place")):
                        places_by_id = {p.get("id"): p for p in (plan.get("places") or []) if isinstance(p, dict)}
                        tp = places_by_id.get(node.get("place")) or {}
                        label = ", ".join(str(v) for v in (tp.get("name"), tp.get("area")) if v)
                        raise ValueError(
                            f"arguments.place ({arguments['place']!r}) does not match target place "
                            f"{node.get('place')!r}{f' ({label})' if label else ''}; omit place or match the targeted block's place"
                        )
                    arguments = {key: value for key, value in arguments.items() if key != "place"}
                bound_target = (day, node, snapshot(plan, target))
        read_from = arguments.get("read_from", "page")
        found, check = "unchecked", None
        fetched_text: str | None = None
        page_excerpt: str | None = None
        adopted_from: str | None = None
        excerpt_adopted = closure = False
        target_date = (target.get("date") if isinstance(target, dict) else None) or arguments.get("date")
        if read_from == "search_snippet":
            check = "A search snippet is not the page; the quote was not checked."
        elif read_from == "connector":
            check = "Read from a connected tool's answer; there is no page for the service to fetch."
        elif arguments["type"] == "fare" and is_fare_results_url(arguments.get("url")):
            # a dynamic fare's page is a results page built for one search (or an OTA/aggregator site, which the
            # service does not visit), so its quote could not be found there: it is recorded as read, unchecked
            check = "A fare is read on a results page built for one search; the service does not fetch it."
        elif arguments.get("check_quote") is False:
            check = "The quote check was not asked for."
        elif self.pages is None:
            check = "No page reader here (synthetic providers); the quote was not checked."
        else:
            try:
                fetched_text = await self.pages.text(arguments["url"])
                found = quote_on(arguments["quote"], fetched_text)
                verbatim_rejected = False
                if found is True and arguments["type"] == "opening_hours" and closure_notice(arguments["quote"]):
                    # it has no opening times to validate; refused as such, the closure itself was on record as unchecked
                    arguments, closure = dict(arguments, type="other"), True
                    check = "A closure notice: recorded as what the page says, not as opening hours."
                elif found is True and arguments["type"] == "opening_hours":
                    ok_verbatim, expanded_excerpt, reject_why = validate_verbatim_hours_quote(
                        arguments["quote"], fetched_text,
                        target_date=target_date,
                        place_name=arguments.get("place") or (target.get("place_id") if isinstance(target, dict) else None),
                    )
                    if not ok_verbatim:
                        found = False
                        verbatim_rejected = True
                        check = reject_why or "The quote does not establish valid opening hours on the fetched page."
                    elif expanded_excerpt:
                        adopted_from = arguments["quote"]
                        arguments = dict(arguments, quote=expanded_excerpt)
                        excerpt_adopted = True
                        check = "Host quote lacked schedule context; recorded the surrounding verbatim opening-hours excerpt."
                elif found is False:
                    check = "The quote is not in the fetched page's text (a page built by scripts may hide it)."
                if found is False and arguments["type"] == "opening_hours" and fetched_text:
                    page_excerpt = hours_excerpt(
                        fetched_text, arguments["quote"],
                        target_date=target_date,
                        place_name=arguments.get("place") or (target.get("place_id") if isinstance(target, dict) else None),
                    )
                    # Route A (Beta): when the host paraphrased/reformatted hours (e.g. 9.00 vs 9:00, Mo-So vs Mon-Sun)
                    # and the page's verbatim excerpt passes the unified opening-hours gate, adopt it.
                    if not verbatim_rejected:
                        ok_adopt, adopt_why = can_adopt_hours_excerpt(
                            arguments["quote"], page_excerpt, target_date=target_date,
                        )
                        if ok_adopt and page_excerpt:
                            adopted_from = arguments["quote"]
                            arguments = dict(arguments, quote=page_excerpt)
                            found = True
                            excerpt_adopted = True
                            check = "Host quote was paraphrased; recorded the page's verbatim opening-hours excerpt."
                        elif adopt_why and ("does not cover" in adopt_why or "covering" in adopt_why):
                            check = f"The quote could not be matched to {target_date}: {adopt_why}."
                elif found is False and arguments["type"] in ("price", "fare") and fetched_text:
                    page_excerpt = price_excerpt(
                        fetched_text, arguments["quote"],
                        place_name=arguments.get("place"),
                    )
                    ok_adopt, adopt_why = can_adopt_price_excerpt(
                        arguments["quote"], page_excerpt, page_text=fetched_text,
                    )
                    if ok_adopt and page_excerpt:
                        adopted_from = arguments["quote"]
                        arguments = dict(arguments, quote=page_excerpt)
                        found = True
                        excerpt_adopted = True
                        check = "Host quote was paraphrased; recorded the page's verbatim price excerpt."
                    elif adopt_why:
                        check = f"The quoted price could not be verified on the fetched page: {adopt_why}."
            except PageUnavailable as error:
                check = f"The page could not be checked: {error.reason}"
        link_note: dict | None = None
        link_summary = ""
        link_evidence_note: str | None = None
        if arguments["type"] == "fare":
            from tripwright import booking_links

            outcome = booking_links.resolve(
                arguments["url"],
                day=arguments.get("date"),
                origin=arguments.get("from"),
                destination=arguments.get("to"),
            )
            if outcome.url is not None:
                try:
                    public_url(outcome.url)
                except ValueError as error:
                    raise ValueError(f"Invalid query arguments: arguments.url {error}, got {outcome.url!r}") from None
            arguments = dict(arguments, url=outcome.url, **({"source": outcome.source} if outcome.url is None and outcome.source else {}))
            if outcome.action == "replaced":
                reason = outcome.reason_en if language == "en" else outcome.reason_zh
                link_note = dict(action="replaced", reason=reason, url=outcome.url)
                link_summary = (f"; original link not stored ({reason}), replaced with the service's prefilled search page"
                                if language == "en" else f"；原链接未存（{reason}），已换成服务预填搜索页")
                link_evidence_note = (f"Original booking link replaced with prefilled search page ({outcome.reason_en}).")
            elif outcome.action == "dropped":
                reason = outcome.reason_en if language == "en" else outcome.reason_zh
                why_none = outcome.why_no_prefill_en if language == "en" else outcome.why_no_prefill_zh
                link_note = dict(action="dropped", reason=reason, why_no_prefill=why_none)
                link_summary = (f"; original link not stored ({reason}): {why_none}; fare recorded without a link"
                                if language == "en" else f"；原链接未存（{reason}），{why_none}；票价已记下但不带链接")
                link_evidence_note = (f"Original booking link dropped ({outcome.reason_en}; {outcome.why_no_prefill_en}).")
        evidence = web_record(arguments, quote_found=found, check=check)
        if adopted_from is not None:
            evidence["host_quote"] = adopted_from
            evidence["excerpt_adopted"] = True
        if bound_target is not None:
            day, node, snap = bound_target
            evidence.update(
                date=day["date"],
                place_id=node.get("place"),
                binding=snap,
                target=dict(target),
            )
            if supports(plan, target, "web_evidence", evidence):
                evidence["facts"] = [target_fact]
        elif pending_target is not None:
            evidence.update(
                date=pending_target["date"],
                place_id=pending_target.get("place_id"),
                binding=None,
                target=dict(pending_target),
                pending_binding=True,
            )
            if (not closure and evidence.get("read_from", "page") == "page"
                    and bool(evidence.get("counts_as_checked"))
                    and evidence.get("quote_found") is not False):
                evidence["facts"] = [target_fact]
        if link_evidence_note:
            evidence["notes"].append(link_evidence_note)
        link_extra = {"link_note": link_note} if link_note else {}
        unmatched = _unmatched_fare_places(evidence)
        unmatched_extra = {"unmatched": unmatched} if unmatched else {}
        if defer_trip_mismatch is not None and evidence.get("type") == "fare":
            with self.store.lock:
                earlier = next((record for record in self._pending_fares(owner) if _same_web_record(record, evidence)), None)
                if earlier is not None:
                    evidence = earlier
                    reused = True
                else:
                    self.pending_fares.setdefault(owner, []).append((time.time(), evidence))
                    reused = False
            counted = evidence["counts_as_checked"]
            summary = (f"暂存报价 {evidence['id']}（未挂进当前行程 {defer_trip_mismatch.get('current')}）：{evidence['claim']}"
                       if language == "zh" else
                       f"Held fare {evidence['id']} outside current trip {defer_trip_mismatch.get('current')}: {evidence['claim']}") + link_summary
            return dict(status="sourced" if counted else "unverified", kind="web_evidence", **fare_cite(evidence, language, zone),
                        evidence=evidence, **link_extra, **unmatched_extra, quote_found=evidence.get("quote_found"), counts_as_checked=counted,
                        **({"reused": True} if reused else {}), stored_in_trip=None,
                        trip_mismatch=defer_trip_mismatch, summary=summary,
                        notice=defer_trip_mismatch.get("say") or "Held in session only: fare date belongs to another trip.")
        # Q19 (2026-11-23) 收到就入库 without copies: the same page and the same quote (or one containing the other), still
        # valid and counted the same, is the record already in the repository; it is returned as it is (`reused`)
        earlier = stored_web(self.store, owner, evidence)
        targeted = bound_target is not None or pending_target is not None
        if earlier is not None:
            earlier_ok = bool(earlier.get("counts_as_checked") and (closure or not targeted or earlier.get("facts")))
            words = ("已存过 {id}（{when} 读的同一页同一句），没再记" if language == "zh" else "Already recorded as {id} (the same page and quote, read {when}); not recorded again")
            if closure:
                reused_notice = CLOSURE_NOTICE
            elif bound_target is not None and earlier_ok:
                reused_notice = (
                    f"Bound to the target block's {target_fact}: propose, commit and recheck recognize it automatically "
                    "(no need to add evidence_ids). Call commit(draft_id) without accept_unverified if no other unverified outside facts remain. "
                    "No plan or locked field changed."
                )
            elif pending_target is not None and earlier_ok:
                reused_notice = (
                    f"Staged {target_fact} for block {pending_target['block_id']} ({pending_target.get('place_id') or 'no place'} on {pending_target['date']}) "
                    "ahead of propose; it will bind automatically when that block is proposed. No plan or locked field changed."
                )
            elif page_excerpt and not excerpt_adopted:
                noun = "price" if arguments["type"] in ("price", "fare") else "hours"
                reused_notice = (
                    f"Quote not found verbatim on the page; copy a verbatim {noun} phrase from page_excerpt and call web_evidence again. "
                    "No plan or locked field changed."
                )
            elif (not targeted and arguments["type"] == "opening_hours" and earlier.get("type") == "opening_hours"
                  and earlier.get("quote_found") is True):
                reused_notice = (
                    UNBOUND_HOURS_AUTOBIND if earlier.get("place")
                    else (UNBOUND_HOURS if plan is None else UNBOUND_HOURS_SAVED)
                )
            else:
                reused_notice = "Recorded only: no plan or locked field changes. To change a protected value, cite this evidence in changes.corrections."
            return dict(status="sourced" if earlier_ok else "unverified", kind="web_evidence",
                        **fare_cite(earlier, language, zone), evidence=earlier, **link_extra, **unmatched_extra,
                        **({"page_excerpt": page_excerpt} if page_excerpt else {}),
                        **({"excerpt_adopted": True} if excerpt_adopted else {}),
                        quote_found=earlier.get("quote_found"), counts_as_checked=earlier.get("counts_as_checked", False), reused=True,
                        summary=words.format(id=earlier["id"], when=earlier.get("fetched_at")) + link_summary,
                        notice=reused_notice)
        self.store.put("evidence", owner, evidence, insert=True)
        counted = evidence["counts_as_checked"]
        verified_here = bool(counted and (closure or not targeted or evidence.get("facts")))
        unverified_reason = evidence.get("not_counted") or (
            f"{target_fact} target requires reading the official page (read_from='page')" if targeted and not evidence.get("facts") else None
        )
        quote_word = {True: "原句在页面上", False: "原句不在抓到的页面上", "unchecked": "原句没核"}[found] if language == "zh" else \
            {True: "quote found on the page", False: "quote not on the fetched page", "unchecked": "quote not checked"}[found]
        why = {"it is a search snippet, not the page itself": "是搜索摘要，不是页面本身",
               "its quote was not found on the page": "原句不在页面上",
               "opening_hours target requires reading the official page (read_from='page')": "营业时间核验须读官网页面（read_from='page'）",
               "ticket_applicability target requires reading the official page (read_from='page')": "票据适用规则核验须读官网页面（read_from='page'）"}.get(unverified_reason, unverified_reason)
        summary = (f"记成证据 {evidence['id']}：{evidence['claim']}（{evidence['source']}，{quote_word}；"
                   f"{'可以写核过，要带原句' if verified_here else '不算核过：' + why}）" if language == "zh" else
                   f"Recorded {evidence['id']}: {evidence['claim']} ({evidence['source']}, {quote_word}; "
                   f"{'may be called checked, with the quote' if verified_here else 'not checked: ' + unverified_reason})") + link_summary
        if unmatched:
            labels = ("、".join(f"{u['field']}={u['value']!r}" for u in unmatched) if language == "zh" else
                      ", ".join(f"{u['field']}={u['value']!r}" for u in unmatched))
            summary += (f"；注意：{labels} 未对上服务地名表，票价已记下（见 unmatched）" if language == "zh" else
                        f"; note: {labels} did not match the service's place table (fare still recorded; see unmatched)")
        if closure:
            recorded_notice = CLOSURE_NOTICE
        elif bound_target is not None and verified_here:
            recorded_notice = (
                f"Bound to the target block's {target_fact}: propose, commit and recheck recognize it automatically "
                "(no need to add evidence_ids). Call commit(draft_id) without accept_unverified if no other unverified outside facts remain. "
                "No plan or locked field changed."
            )
        elif pending_target is not None and verified_here:
            recorded_notice = (
                f"Staged {target_fact} for block {pending_target['block_id']} ({pending_target.get('place_id') or 'no place'} on {pending_target['date']}) "
                "ahead of propose; it will bind automatically when that block is proposed. No plan or locked field changed."
            )
        elif page_excerpt and not excerpt_adopted:
            noun = "price" if arguments["type"] in ("price", "fare") else "hours"
            recorded_notice = (
                f"Quote not found verbatim on the page; copy a verbatim {noun} phrase from page_excerpt and call web_evidence again. "
                "No plan or locked field changed."
            )
        elif not targeted and arguments["type"] == "opening_hours" and found is True:
            recorded_notice = (
                UNBOUND_HOURS_AUTOBIND if arguments.get("place")
                else (UNBOUND_HOURS if plan is None else UNBOUND_HOURS_SAVED)
            )
        else:
            recorded_notice = "Recorded only: no plan or locked field changes. To change a protected value, cite this evidence in changes.corrections."
        response = dict(status="sourced" if verified_here else "unverified", kind="web_evidence", **fare_cite(evidence, language, zone),
                        evidence=evidence, **link_extra, **unmatched_extra,
                        **({"page_excerpt": page_excerpt} if page_excerpt else {}),
                        **({"excerpt_adopted": True} if excerpt_adopted else {}),
                        quote_found=found, counts_as_checked=counted, summary=summary,
                        notice=recorded_notice)
        if not verified_here and unverified_reason:
            response["reason"] = unverified_reason
        if evidence.get("type") == "fare":
            response = self._with_nights(owner, response, language, plan, evidence=evidence,
                                         trip_scope=trip_scope or self._trip_scope(owner, None, plan))
        return response

    def _fare_anchor_dates(self, evidence: dict | None) -> list[Date]:
        from tripwright import stays

        if not evidence:
            return []
        if d := stays.day(evidence.get("date")):
            return [d]
        today = aware(evidence["fetched_at"]).date() if evidence.get("fetched_at") else clock().date()
        claim = str(evidence.get("claim") or "")
        leg = None if evidence.get("place") else stays.claim_leg(
            claim, today, origin=evidence.get("from"), destination=evidence.get("to")
        )
        if leg and (d := stays.day(leg[2])):
            return [d]
        if rday := stays.room_day(claim, today):
            if d := stays.day(rday):
                return [d]
        if d := stays.first_date(claim, today):
            return [d]
        return []

    def _with_nights(self, owner: str, response: dict, language: str, plan: dict | None, *,
                     evidence: dict | None = None, trip_scope: tuple[str, str | None] | None = None) -> dict:
        """A recorded fare's answer with `stay` after `say`, and one sentence at the end of `say`, while this trip's
        legs (fare claims and links legs) put a night on the way whose room price is not recorded yet. In 24 replayed
        overnight questions every host recorded its flight fares and sent only the ground leg to links, so neither
        alone showed the night (2026-12-13); told once, as a step it may skip, hosts in 10 replays offered to look the
        room up later and priced none, while they recorded two or three more fares after it: so every fare answer
        repeats it until a room fare for that night is recorded."""
        from tripwright import stays

        scope = trip_scope if trip_scope is not None else self._trip_scope(owner, None, plan)
        legs = stays.relevant_legs(self._session_legs(owner, scope), self._fare_anchor_dates(evidence), plan=plan)
        found = stays.nights(legs, booked=stays.plan_legs(plan)[1])
        # a night planned on board is priced only as another way, which links' stay names; a fare does not repeat it
        rooms = [night for night in found if not night.get("on_board")]
        new = stays.unpriced(rooms, self._priced(owner))
        # a ride that arrives after the next leg leaves is said once: its legs stay in the session for 12 hours
        clashes = [said for night in found if night.get("clash")
                   and (said := stays.to_say(night, self._told(scope))) is not None and said.get("clash")]
        if clashes:
            new = sorted(new + clashes, key=lambda night: night["checkin"])
        if not new:
            return response
        self._told(scope).update(key for night in new for key in stays.said_keys(night))
        head = {key: response[key] for key in ("status", "kind", "cite", "say") if key in response}
        if "say" in head:
            head["say"] = head["say"] + stays.reminder(new, language)
        return dict(head, stay=stays.block(new, language), **{key: value for key, value in response.items() if key not in head})

    async def _geocode_place(self, text: str, *, fresh: bool = False,
                             viewbox: tuple[float, float, float, float] | None = None) -> Sourced[list[Place]]:
        """Geocode a place/city name with case/whitespace-normalized in-memory caching (keyed by query and viewbox)."""
        from tripwright.providers.nominatim import NominatimProvider

        cleaned = re.sub(r"\s+", " ", text.strip())
        key = (cleaned.casefold(), viewbox)
        cached = self._geocode_cache.get(key)
        if cached is not None and not fresh and (cached.valid_until is None or clock() < cached.valid_until):
            return deepcopy(cached)
        extra: dict[str, object] = {}
        if isinstance(self.geocode, NominatimProvider):
            if fresh:
                extra["fresh"] = True
            if viewbox is not None:
                extra["viewbox"] = viewbox
        sourced = await self.geocode.search(cleaned, limit=5, **extra)
        self._geocode_cache[key] = deepcopy(sourced)
        if len(self._geocode_cache) > 500:
            self._geocode_cache.pop(next(iter(self._geocode_cache)))
        return sourced

    @staticmethod
    def _is_duplicate_place(first: Place, second: Place) -> bool:
        """Whether two geocoder hits represent the exact same OSM object (`osm_type`/`osm_id`), or — for non-OSM
        stubs lacking `osm_ref` — have identical coordinates. Never guesses by distance or administrative hierarchy."""
        if first.osm_ref and second.osm_ref:
            return first.osm_ref == second.osm_ref
        if not first.osm_ref and not second.osm_ref:
            return (first.lat, first.lon) == (second.lat, second.lon)
        return False

    async def _resolve_named_place(self, said: str, kind: str, plan: dict | None, language: str, *,
                                   fresh: bool = False) -> tuple[Place | None, dict]:
        """Resolve a non-stored city/place name via `self.geocode` for `weather` and `opening`.
        Biases Nominatim toward the current trip's region (`viewbox`), deduplicates only identical OSM objects
        (or identical coordinates for non-OSM stubs), stably prefers hits within `FAR_KM` of the trip when mixed,
        and marks results farther than `FAR_KM` from the trip as uncertain with used place + candidates.
        Returns `(chosen_place, info_fields)` or `(None, unverified_response)` when not found."""
        region = _trip_region(plan)
        viewbox = _trip_viewbox(plan)
        sourced = await self._geocode_place(said, fresh=fresh, viewbox=viewbox)
        hits = list(sourced.value or [])
        distinct: list[Place] = []
        for hit in hits:
            if not any(self._is_duplicate_place(hit, prev) for prev in distinct):
                distinct.append(hit)
        if not distinct:
            stored_hint = ""
            saved = [f"{p['id']} ({p.get('name_local') or p['name']})" for p in (plan or {}).get("places", []) if p.get("coords")]
            if saved:
                stored_hint = (f" 已存地点：{', '.join(saved[:5])}。" if language == "zh"
                               else f" Stored places: {', '.join(saved[:5])}.")
            if language == "zh":
                reason = f"找不到地点「{said}」，无法解析坐标。"
                consequence = "无法核实该地点的天气。" if kind == "weather" else "无法核实该地点的营业时间。"
                alternative = f"请补充国家或地区名（如「城市, 国家」），或直接传 {{name, lat, lon}} 重查。{stored_hint}".strip()
            else:
                reason = f"Could not find place {said!r} to resolve coordinates."
                consequence = f"Could not verify {kind} for this place."
                alternative = f"Add a country or region name (e.g. 'City, Country'), or pass {{name, lat, lon}} directly.{stored_hint}"
            return None, dict(status="unverified", kind=kind, reason=reason, consequence=consequence,
                              alternative=alternative, summary=f"{reason} {alternative}".strip())
        away: float | None = None
        if region:
            def _dist(hit: Place) -> float:
                return min(kilometres((hit.lat, hit.lon), pt) for pt in region)

            near = [hit for hit in distinct if _dist(hit) <= FAR_KM]
            far = [hit for hit in distinct if _dist(hit) > FAR_KM]
            if near and far:
                distinct = near + far
            away = _dist(distinct[0])
        chosen = distinct[0]
        resolved_place = dict(said=said, name=chosen.name, lat=chosen.lat, lon=chosen.lon,
                              **({"id": chosen.id} if chosen.id else {}), source=sourced.source)
        info: dict = dict(resolved_place=resolved_place)
        cands = [dict(name=p.name, lat=p.lat, lon=p.lon, **({"id": p.id} if p.id else {})) for p in distinct]
        if away is not None and away > FAR_KM:
            distance_km = round(away)
            if language == "zh":
                listed = "；".join(f"{c['name']}（{c['lat']:.4f}, {c['lon']:.4f}）" for c in cands)
                if len(cands) == 1:
                    summary = (f"「{said}」解析到 {chosen.name}（{chosen.lat:.4f}, {chosen.lon:.4f}），"
                               f"距当前行程最近地点约 {distance_km} 公里，不当作确定结果；"
                               f"如指行程附近的地点，请补充城市/国家名或传入 {{name, lat, lon}} 重查。候选：{listed}。")
                else:
                    summary = (f"「{said}」匹配到 {len(cands)} 处候选，暂按首位 {chosen.name}（{chosen.lat:.4f}, {chosen.lon:.4f}）查询，"
                               f"但距当前行程最近地点约 {distance_km} 公里，不当作确定结果；"
                               f"如指别处，请补充城市/国家名或将对应候选的 {{name, lat, lon}} 传入 place 重查。候选：{listed}。")
            else:
                listed = "; ".join(f"{c['name']} ({c['lat']:.4f}, {c['lon']:.4f})" for c in cands)
                if len(cands) == 1:
                    summary = (f"{said!r} resolved to {chosen.name} ({chosen.lat:.4f}, {chosen.lon:.4f}), "
                               f"about {distance_km} km from the nearest place in this trip, so it is not treated as certain. "
                               f"If you meant a place near the trip, add a city/country or pass {{name, lat, lon}} as place. "
                               f"Candidates: {listed}.")
                else:
                    summary = (f"{said!r} matched {len(cands)} candidates; tentatively used {chosen.name} "
                               f"({chosen.lat:.4f}, {chosen.lon:.4f}), about {distance_km} km from the nearest place in this trip "
                               f"and not treated as certain. Add a city/country or pass the right candidate's {{name, lat, lon}} as place. "
                               f"Candidates: {listed}.")
            info.update(ambiguous=True, far_from_trip=True, distance_from_trip_km=distance_km, candidates=cands, summary=summary)
        elif len(distinct) > 1:
            if language == "zh":
                listed = "；".join(f"{c['name']}（{c['lat']:.4f}, {c['lon']:.4f}）" for c in cands)
                summary = (f"「{said}」匹配到 {len(cands)} 处候选，本次按首位 {chosen.name}（{chosen.lat:.4f}, {chosen.lon:.4f}）查询；"
                           f"如指别处，请补充国家/地区名或将对应候选的 {{name, lat, lon}} 传入 place 重查。候选：{listed}。")
            else:
                listed = "; ".join(f"{c['name']} ({c['lat']:.4f}, {c['lon']:.4f})" for c in cands)
                summary = (f"{said!r} matched {len(cands)} candidates; used first hit {chosen.name} ({chosen.lat:.4f}, {chosen.lon:.4f}). "
                           f"If you meant another place, add a country/region or pass its {{name, lat, lon}} as place. "
                           f"Candidates: {listed}.")
            info.update(ambiguous=True, candidates=cands, summary=summary)
        return chosen, info

    async def _query(self, owner: str, kind: str, arguments: dict, plan: dict | None, *, zone: str | None = None,
                     language: str = "zh") -> dict:
        target = arguments.get("target")
        saved_info: dict = {}  # what `kind="saved"` says besides its values: unknown ids, the group a `list` opened
        if target:
            if plan is None:
                raise ValueError("A fact target needs a current plan or draft")
            if kind == "opening" and target.get("fact") == "opening_hours":
                day, subject, node, origin, destination = locate(plan, target)
                if target.get("place_id", node.get("place")) != node.get("place"):
                    raise ValueError("Fact target branch does not match the planned branch")
                opening_target = opening_hours_target(
                    node["id"], day["date"], place_id=node.get("place"), draft_id=target.get("draft_id"),
                )
                record = opening_hours_record(opening_target)
                return dict(status="unverified", reason=OPENING_HOURS_REMEDY_REASON, target=opening_target, record=record,
                            consequence="The branch may be closed.",
                            alternative="Read the exact branch's official page and call query(kind='web_evidence', arguments=record.arguments), or choose a confirmed alternative.")
            expected_kind, derived = request_for(plan, target)
            if kind != expected_kind or any(key in arguments and arguments[key] != value for key, value in derived.items()):
                raise ValueError("Query arguments do not match the targeted plan fact")
            arguments = dict(derived, target=target, fresh=arguments.get("fresh", False))
        try:
            until_info = None
            pair = None
            assumed_tz = None
            place_info = None
            if kind == "transit":
                if arguments.get("action") == "stops":
                    sourced = await self.transit.stops(arguments["text"], limit=min(20, max(1, arguments.get("limit", 8))))
                else:
                    from tripwright.providers.transitous import ambiguous_ends, coords_timezone, origin_timezone

                    name = self._zone(arguments, plan, zone)
                    live = isinstance(self.transit, LIVE)
                    naive_keys = _naive_iso_keys(arguments, ("when", "until")) if name is None else []

                    if naive_keys:
                        origin_where = await self._where(plan, arguments, "origin")
                        dest_where = await self._where(plan, arguments, "destination")
                        if live:
                            pair = await self.transit.resolve_pair(origin_where, dest_where, fresh=bool(arguments.get("fresh")))
                            flagged = ambiguous_ends(pair, empty_results=False)
                            if flagged:
                                return _ambiguous_stop_response(flagged, language)
                            tz_info = origin_timezone(pair.origin.sourced.value)
                        else:
                            coords = coordinates(plan, origin_where)
                            found_tz = coords_timezone(coords[0], coords[1]) if coords else None
                            tz_info = (found_tz, "origin_coords") if found_tz else None
                        if tz_info is None:
                            raise ValueError(
                                f"Invalid query arguments: arguments.{naive_keys[0]} needs a timezone "
                                f"(could not determine origin's timezone): include a timezone offset "
                                f"(e.g. {_OFFSET_EXAMPLE}) or pass arguments.timezone"
                            )
                        inferred_tz, tz_source = tz_info
                        arguments = _localize_keys(arguments, ("when", "until"), inferred_tz)
                        name = inferred_tz
                        when_dt = aware(arguments["when"])
                        origin_label = (pair.origin.sourced.value.get("label") if pair else None) or origin_where
                        dest_label = (pair.destination.sourced.value.get("label") if pair else None) or dest_where
                        dest_tz_info = origin_timezone(pair.destination.sourced.value) if pair else None
                        if dest_tz_info is None and not live:
                            dest_coords = coordinates(plan, dest_where)
                            dest_found = coords_timezone(dest_coords[0], dest_coords[1]) if dest_coords else None
                            dest_tz_info = (dest_found, "origin_coords") if dest_found else None
                        assumed_tz = _assumed_timezone_note(
                            inferred_tz, origin_label, when_dt,
                            dest_tz_info[0] if dest_tz_info else None, dest_label, language,
                        )
                        assumed_tz["source"] = tz_source
                    else:
                        origin_where = None
                        dest_where = None

                    extra = {"timezone_name": name} if name and live else {}
                    if arguments.get("until") is not None:
                        when = aware(arguments["when"])
                        tz_name = name or str(when.tzinfo)
                        tz_until = ZoneInfo(tz_name) if "/" in tz_name or tz_name == "UTC" else when.tzinfo
                        until_at = moment(arguments["until"], arguments.get("date") or when.astimezone(tz_until).date().isoformat(),
                                          tz_until, "until")
                        if until_at <= when:
                            if len(arguments["until"]) == 5 and not arguments.get("date"):
                                until_at += timedelta(days=1)  # an HH:MM earlier than `when` means the next day
                            else:
                                raise ValueError(f"Invalid query arguments: arguments.until must come after arguments.when, got "
                                                 f"{arguments['until']!r} (when is {views.clock(when, tz_until)})")
                        if origin_where is None:
                            origin_where = await self._where(plan, arguments, "origin")
                            dest_where = await self._where(plan, arguments, "destination")
                        if live and pair is None:
                            pair = await self.transit.resolve_pair(origin_where, dest_where, fresh=bool(arguments.get("fresh")))
                            flagged = ambiguous_ends(pair, empty_results=False)
                            if flagged:
                                return _ambiguous_stop_response(flagged, language)
                        if live and pair is not None:
                            extra["resolved_ends"] = (pair.origin.sourced, pair.destination.sourced)
                        found, sources, limited = await self._window(origin_where, dest_where, when, until_at, extra)
                        expiring = [item.valid_until for item in sources if item.valid_until is not None]
                        sourced = Sourced(found, sources[0].source, min(item.fetched_at for item in sources),
                                          min(expiring) if expiring else None, stale=any(item.stale for item in sources),
                                          notes=list(dict.fromkeys(note for item in sources for note in item.notes)),
                                          meta=self._meta(sources[0], sources))
                        until_info = dict(at=until_at, limited=limited, pages=len(sources))
                    else:
                        when = aware(arguments["when"])
                        if origin_where is None:
                            origin_where = await self._where(plan, arguments, "origin")
                            dest_where = await self._where(plan, arguments, "destination")
                        if live and pair is None:
                            pair = await self.transit.resolve_pair(origin_where, dest_where, fresh=bool(arguments.get("fresh")))
                            flagged = ambiguous_ends(pair, empty_results=False)
                            if flagged:
                                return _ambiguous_stop_response(flagged, language)
                        if live and pair is not None:
                            extra["resolved_ends"] = (pair.origin.sourced, pair.destination.sourced)
                        sourced = await self.transit.plan(origin_where, dest_where,
                                                          when, arrive_by=arguments.get("arrive_by", False),
                                                          limit=min(10, max(1, arguments.get("limit", 5))),
                                                          **({"fresh": True} if arguments.get("fresh") and live else {}),
                                                          **extra)
            elif kind == "weather":
                raw_place = arguments["place"]
                if isinstance(raw_place, str):
                    chosen, place_info = await self._resolve_named_place(
                        raw_place, "weather", plan, language, fresh=bool(arguments.get("fresh"))
                    )
                    if chosen is None:
                        return place_info
                    place = chosen
                    arguments = dict(arguments, place=dict(name=chosen.name, lat=chosen.lat, lon=chosen.lon,
                                                           **({"id": chosen.id} if chosen.id else {})))
                else:
                    place = Place(**raw_place)
                sourced = await self.weather.day(place, arguments["date"],
                                                **({"fresh": True} if arguments.get("fresh") and isinstance(self.weather, OpenMeteoProvider) else {}))
            elif kind == "geocode":
                sourced = await self.geocode.search(arguments["text"], limit=min(20, max(1, arguments.get("limit", 5))))
            elif kind in ("nearby", "saved"):
                places = (plan or {}).get("places", [])
                if kind == "saved":
                    # 2026-11-12 (the user: guides sent as screenshots and the agent's research become the user's own
                    # database for later answers) and 2026-11-23 (Q19: the database is the user's Git repository; the
                    # core is finding the right entries in it): ranked over places, days, bookings, the ledger, web
                    # checks, earlier lookups and the user's own messages, each with where it came from (recall.py).
                    # Before, every space-separated word had to occur verbatim, so a Chinese phrase or a few words
                    # found nothing (11 of 17 calls in the 11-22 replays) and an empty text returned everything.
                    # 2026-11-24 (route F, the catalog in `turn`'s recall): `ids` fetches the entries a catalog row names,
                    # `list` opens a group of `catalog.omitted` or a `+n` row; `text` is as before
                    if arguments.get("ids") is not None:
                        values, saved_info = self._saved_ids(owner, plan, arguments["ids"], zone=self._zone(arguments, plan, zone),
                                                             language=language)
                    elif arguments.get("list") is not None:
                        values, saved_info = self._saved_list(owner, plan, arguments["list"], zone=self._zone(arguments, plan, zone),
                                                              language=language, offset=arguments.get("offset", 0))
                    else:
                        values = self._saved(owner, plan, arguments.get("text", ""), zone=self._zone(arguments, plan, zone),
                                             language=language, limit=min(20, max(1, int(arguments.get("limit", 8)))))
                else:
                    latitude, longitude = arguments["lat"], arguments["lon"]
                    values = []
                    for place in places:
                        if not place.get("coords"):
                            continue
                        place_latitude, place_longitude = place["coords"]
                        delta_latitude = math.radians(place_latitude - latitude)
                        delta_longitude = math.radians(place_longitude - longitude)
                        haversine = math.sin(delta_latitude / 2) ** 2 + math.cos(math.radians(latitude)) * math.cos(math.radians(place_latitude)) * math.sin(delta_longitude / 2) ** 2
                        distance = 6371 * 2 * math.asin(min(1, math.sqrt(haversine)))
                        if distance <= arguments.get("km", 5):
                            values.append(dict(place=place, distance_km=round(distance, 3)))
                    values.sort(key=lambda place: place["distance_km"])
                fetched = clock()
                sourced = Sourced(values, "user-saved places" + ("" if kind == "nearby" else ", facts, items, web checks and earlier lookups") + "; not live opening or ticket data", fetched, None)
            elif kind == "opening":
                raw_place = arguments.get("place")
                opening_extra = {}
                if isinstance(raw_place, str):
                    chosen, place_info = await self._resolve_named_place(
                        raw_place, "opening", plan, language, fresh=bool(arguments.get("fresh"))
                    )
                    if chosen is None:
                        return place_info
                    opening_extra = place_info
                return dict(
                    status="unverified",
                    reason=(
                        "No opening-hours provider is configured; read the exact branch's official page and record it with "
                        "query(kind='web_evidence', type='opening_hours', read_from='page', target=<block target from propose/recheck>)."
                    ),
                    consequence="The branch may be closed.",
                    alternative="Read the branch's official page and record it with web_evidence, or choose a confirmed alternative.",
                    **opening_extra,
                )
            else:
                raise ValueError("Unknown query kind")
        except ProviderUnavailable as error:
            return {**dict(status="unverified", provider=error.provider, reason=error.reason, retryable=error.retryable,
                           consequence="The relevant fact could not be verified.", alternative="Confirm locally or retain the previous safe plan."),
                    **(lookup_failed("unavailable", language) if kind == "transit" else {})}
        fetched = sourced.fetched_at.isoformat()
        valid_until = sourced.valid_until.isoformat() if sourced.valid_until else None
        aware(fetched)
        if valid_until:
            aware(valid_until)
        evidence = dict(id=identifier("EV"), value=json_value(sourced.value), source=sourced.source,
                        fetched_at=fetched, valid_until=valid_until, stale=sourced.stale, notes=sourced.notes,
                        kind=kind, date=arguments.get("date") or (arguments.get("when", "")[:10] or None),
                        place_id=arguments.get("place_id"), facts=[],
                        **({"question": {key: arguments[key] for key in ("origin", "destination", "place", "when", "date") if key in arguments}}
                           if kind in LOOKUPS else {}))
        if target:
            day, subject, node, origin, destination = locate(plan, target)
            evidence.update(date=day["date"], place_id=node.get("place"), binding=snapshot(plan, target),
                            target=dict(target), synthetic=sourced.source.startswith("demo:"))
            if (not evidence["synthetic"] and not sourced.stale and sourced.valid_until is not None
                    and supports(plan, target, kind, sourced.value)):
                evidence["facts"] = [target["fact"]]
        shown = None
        if kind == "transit" and arguments.get("action") != "stops":
            # Per leg, in the trip's zone, with the span searched (A5): an answer never reads a UTC clock time or a
            # door-to-door start as a vehicle's departure, and says "the only" or "the last" only inside the window.
            name = (assumed_tz["timezone"] if assumed_tz else None) or self._zone(arguments, plan, zone) or str(aware(arguments["when"]).tzinfo)
            tz = ZoneInfo(name) if "/" in name or name == "UTC" else aware(arguments["when"]).tzinfo
            when = aware(arguments["when"])
            arrive_by = bool(arguments.get("arrive_by"))
            from tripwright.providers.transitous import is_carpool

            itineraries = sorted(sourced.value, key=lambda itinerary: (is_carpool(itinerary), itinerary.depart))
            meta = self._meta(sourced, [sourced])
            notes = self._coverage(meta, language)
            if pair is not None and not itineraries and not any(note["kind"] in ("not_yet", "too_old") for note in notes):
                from tripwright.providers.transitous import ambiguous_ends

                flagged = ambiguous_ends(pair, empty_results=True)
                if flagged:
                    return _ambiguous_stop_response(flagged, language)
            span = views.window(itineraries, tz, start=None if arrive_by else when, end=when if arrive_by else None,
                                arrive_by=arrive_by, language=language)
            if until_info is not None:
                span = window_until(itineraries, when, until_info["at"], until_info["limited"], until_info["pages"], tz, language)
            if not itineraries and any(note["kind"] in ("not_yet", "too_old") for note in notes):
                span = dict(span, text=next(note["text"] for note in notes if note["kind"] in ("not_yet", "too_old")))
            region = feed_region(self._feeds(meta))
            ref_date = when.astimezone(tz).date() if until_info is None else None
            connections = [views.connection_view(itinerary, tz, language, reference_date=ref_date) for itinerary in itineraries]
            cross_day = {}
            if ref_date is not None and any(c.get("other_day") for c in connections):
                cross_day = dict(
                    query_date=ref_date.isoformat(),
                    same_day_connections=[c for c in connections if not c.get("other_day")],
                    other_day_connections=[c for c in connections if c.get("other_day")],
                )
            # A9: an until window tells every departure it found; a plain lookup tells the first TOLD.
            told = [views.sentence(view, language) for view in (connections if until_info is not None else connections[:TOLD])]
            ends = (end_name(plan, arguments["origin"], meta.get("origin")), end_name(plan, arguments["destination"], meta.get("destination")))
            reports, offer = trip_sources(self.store, owner, plan, region, language)
            prefix = ([assumed_tz["text"]] if assumed_tz else []) + head_sentences(meta, notes, language)
            shown = dict(timezone=name, **cross_day, connections=connections, window=span, coverage=notes, offer=offer,
                         how_to_check=how_to_check(connections[0] if connections else None, ends, region, notes, language, reports),
                         searched=searched(meta), note=views.result_note(connections, language),
                         sentences=prefix + told + [span["text"]],
                         **({"timezone_assumed": assumed_tz} if assumed_tz else {}))
            shown["summary"] = (window_summary(shown["connections"], span, language) if until_info is not None
                                else transit_summary(shown["connections"], span, language))
            if until_info is not None:
                shown["sentences"].append(shown["summary"])
                until_info["told_from"] = len(prefix)
            if sourced.source.startswith("demo:"):
                demo_marked(shown, language)
            evidence.update(value=json_value(views.localized(sourced.value, tz)), window=span, coverage=notes, sentences=shown["sentences"])
            if not itineraries and any(note["kind"] in ("not_yet", "too_old") for note in notes):
                shown.update(reason=span["text"])
        self.store.put("evidence", owner, evidence, insert=True)
        uncovered = bool(shown and shown.get("reason"))
        response = dict(status="unverified" if uncovered or sourced.stale or sourced.source.startswith("demo:") or target and not evidence["facts"] else "sourced",
                        evidence=evidence, notice="Only facts explicitly bound to the matching plan object can pass; weather evidence establishes forecast availability, not outdoor safety.")
        if shown and until_info is not None:
            response["evidence"] = until_page(shown, evidence, arguments.get("offset") or 0, until_info["told_from"], language)
        if shown:
            response.update(shown)
        if saved_info:
            response.update(saved_info)
        if place_info:
            response.update(place_info)
            if place_info.get("far_from_trip"):
                response["status"] = "unverified"
                response.setdefault("reason", place_info.get("summary"))
        if target and not evidence["facts"]:
            response.update(reason="The provider result does not establish this exact planned fact, or is synthetic/stale.",
                            consequence="The planned connection or external condition remains unverified.",
                            alternative="Confirm against the exact first-hand source or retain a safe fallback.")
        return response

    async def _self_fetch_place_page(
        self, owner: str, candidate: dict, place: dict, day_date: str, block: dict,
        opening_target: dict, target: dict, urls: list[tuple[str, str]],
        page_cache: dict[str, tuple[FetchedPage | None, str | None]],
        *, need_hours: bool, need_price: bool,
    ) -> tuple[dict | None, dict | None]:
        """Route A (Gamma): fetch a place's official URL(s) (with at most one same-origin hop to an hours/price
        subpage), bind opening hours if needed & covering `day_date`, record any ticket price excerpt if needed,
        and otherwise report explicit unavailable reasons (D-88 6, D-91)."""
        if not urls or (not need_hours and not need_price):
            return None, None

        async def fetch_once(url: str) -> tuple[FetchedPage | None, str | None]:
            if url in page_cache:
                return page_cache[url]
            try:
                page = await self.pages.fetch(url)
                if page.js_only:
                    res = (page, f"{url}: page needs script rendering")
                else:
                    res = (page, None)
            except PageUnavailable as error:
                res = (None, f"{url}: {error.reason}")
            page_cache[url] = res
            return res

        place_label = " ".join(str(place.get(k) or "") for k in ("name", "name_local") if place.get(k)).strip() or place["id"]
        place_hint = f"{place_label} {place.get('kind') or ''}"
        fetched: list[FetchedPage] = []
        errors: list[str] = []
        hours_hit: tuple[str, str] | None = None
        price_hit: tuple[str, str] | None = None

        # Fetch up to 2 structured official URLs directly (hours_source / links / price.source / verified hours evidence)
        for _role, url in urls[:2]:
            page, err = await fetch_once(url)
            if err:
                errors.append(err)
            if page is not None and not page.js_only:
                fetched.append(page)
                if need_hours and hours_hit is None:
                    h_ex = extract_page_hours(page.text, target_date=day_date, place_name=place_label)
                    if h_ex:
                        hours_hit = (page.final_url, h_ex)
                if need_price and price_hit is None:
                    p_ex = extract_page_price(page.text, place_name=place_label)
                    if p_ex:
                        price_hit = (page.final_url, p_ex)

        # At most 1 same-origin hop for hours if needed and not found on direct URL(s)
        if need_hours and hours_hit is None:
            for page in list(fetched):
                hop = pick_same_origin_link(page.final_url, page.links, kind="hours", place_hint=place_hint)
                if hop and hop not in page_cache:
                    hop_page, err = await fetch_once(hop)
                    if err:
                        errors.append(err)
                    if hop_page is not None and not hop_page.js_only:
                        fetched.append(hop_page)
                        h_ex = extract_page_hours(hop_page.text, target_date=day_date, place_name=place_label)
                        if h_ex:
                            hours_hit = (hop_page.final_url, h_ex)
                        if need_price and price_hit is None:
                            p_ex = extract_page_price(hop_page.text, place_name=place_label)
                            if p_ex:
                                price_hit = (hop_page.final_url, p_ex)
                    break

        # At most 1 same-origin hop for ticket price if needed and not found yet
        if need_price and price_hit is None:
            for page in list(fetched):
                hop = pick_same_origin_link(page.final_url, page.links, kind="price", place_hint=place_hint)
                if hop and hop not in page_cache:
                    hop_page, err = await fetch_once(hop)
                    if err:
                        errors.append(err)
                    if hop_page is not None and not hop_page.js_only:
                        p_ex = extract_page_price(hop_page.text, place_name=place_label)
                        if p_ex:
                            price_hit = (hop_page.final_url, p_ex)
                    break

        price_extra: dict = {}
        price_note: dict | None = None
        if need_price:
            price_target = dict(place_id=place["id"], block_id=block["id"], date=day_date, fact="price")
            if price_hit is not None:
                p_url, p_quote = price_hit
                p_rec = web_record(
                    dict(type="price", read_from="page", url=p_url, quote=p_quote,
                         claim=f"{place_label} ticket price (service fetch)", place=place.get("name")),
                    quote_found=True, check="Extracted by service self-fetch from official page.",
                )
                p_rec.update(place_id=place["id"], facts=["price"], source_by="service_fetch")
                prior_p = stored_web(self.store, owner, p_rec)
                if prior_p is None:
                    self.store.put("evidence", owner, p_rec, insert=True)
                else:
                    if prior_p.get("place_id") != place["id"] or "price" not in (prior_p.get("facts") or []):
                        prior_p = dict(prior_p, place_id=place["id"],
                                       facts=list(dict.fromkeys([*(prior_p.get("facts") or []), "price"])))
                        self.store.put("evidence", owner, prior_p)
                    p_rec = prior_p
                price_extra = dict(price_status="sourced", price_url=p_url, price_excerpt=p_quote, price_evidence_id=p_rec["id"])
                price_note = dict(
                    target=price_target, fact="price", status="sourced", source="service_fetch",
                    url=p_url, quote=p_quote, evidence_id=p_rec["id"],
                    reason="Service fetched official page and recorded verbatim ticket price.",
                )
            else:
                if errors and not fetched:
                    p_reason = "; ".join(errors)
                elif errors:
                    p_reason = f"Official page had no readable ticket price; fetch issues: {'; '.join(errors)}"
                else:
                    p_reason = "Official page had no readable ticket price (script-loaded or not listed on page)."
                price_extra = dict(price_status="unavailable", price_reason=p_reason)
                price_note = dict(
                    target=price_target, fact="price", status="unavailable", source="service_fetch",
                    urls=[u for _, u in urls], reason=p_reason,
                )

        hours_note: dict | None = None
        if need_hours:
            if hours_hit is not None:
                h_url, h_quote = hours_hit
                snap = snapshot(candidate, target)
                h_rec = web_record(
                    dict(type="opening_hours", read_from="page", url=h_url, quote=h_quote,
                         claim=f"{place_label} opening hours on {day_date} (service fetch)", date=day_date),
                    quote_found=True, check="Extracted by service self-fetch from official page.",
                )
                h_rec.update(date=day_date, place_id=block.get("place"), binding=snap, target=dict(opening_target),
                             source_by="service_fetch")
                if supports(candidate, opening_target, "web_evidence", h_rec):
                    h_rec["facts"] = ["opening_hours"]
                    prior_h = stored_web(self.store, owner, h_rec)
                    if prior_h is None:
                        self.store.put("evidence", owner, h_rec, insert=True)
                    else:
                        h_rec = prior_h
                    hours_note = dict(
                        target=opening_target, fact="opening_hours", status="sourced", source="service_fetch",
                        url=h_url, quote=h_quote, evidence_id=h_rec["id"],
                        reason="Service fetched official page and bound opening_hours covering this date.",
                        **price_extra,
                    )
            if hours_note is None:
                if errors and not fetched:
                    unavail_reason = "; ".join(errors)
                elif errors:
                    unavail_reason = f"Official page had no opening hours covering {day_date}; fetch issues: {'; '.join(errors)}"
                else:
                    unavail_reason = f"Official page had no opening hours covering {day_date} (next season unpublished or not listed on page)."
                hours_note = dict(
                    target=opening_target, fact="opening_hours", status="unavailable", source="service_fetch",
                    urls=[u for _, u in urls], reason=unavail_reason,
                    record=opening_hours_record(opening_target), **price_extra,
                )
        return hours_note, price_note

    async def recheck(self, owner: str, plan: dict, *, draft_id: str | None = None) -> tuple[dict, list[dict]]:
        candidate = deepcopy(plan)
        bind_web_evidence_for_plan(self.store, owner, candidate, at=now())
        places = {place["id"]: place for place in candidate["places"]}
        bookings = {b["id"]: b for b in candidate.get("bookings", [])}
        requests = []
        notes = []
        page_cache: dict[str, tuple[FetchedPage | None, str | None]] = {}
        price_checked_places: set[str] = set()
        for day in candidate["days"]:
            for anchor in day["anchors"]:
                requests.append(("transit", anchor, dict(anchor_id=anchor["id"], date=day["date"], fact="hard_node")))
            for option in day["plans"]:
                for track in option["tracks"]:
                    for block in track["blocks"]:
                        target = dict(block_id=block["id"], date=day["date"])
                        if block["kind"] == "travel" and block.get("mode") != "walk":
                            requests.append(("transit", block, dict(target, fact="timetable")))
                        if outdoor(block, places.get(block.get("place"))):
                            requests.append(("weather", block, dict(target, fact="weather")))
                        if block["kind"] in ("visit", "meal"):
                            from tripwright.checks import evidence_status

                            opening_target = opening_hours_target(
                                block["id"], day["date"], place_id=block.get("place"), draft_id=draft_id,
                            )
                            has_hours = evidence_status(
                                self.store, owner, block.get("evidence_ids", []),
                                day=day["date"], place=block.get("place"), fact="opening_hours",
                                at=now(), binding=snapshot(candidate, target),
                            )
                            pid = block.get("place")
                            place_obj = places.get(pid) if pid else None
                            stub_check = dict(
                                id=f"evidence:{day['date']}:{block['id']}:opening_hours",
                                details=dict(place=pid),
                                record=opening_hours_record(opening_target),
                            )
                            is_non_noise = place_obj is not None and verify_noise_reason(candidate, stub_check) is None
                            need_price = bool(
                                is_non_noise and pid and pid not in price_checked_places
                                and not place_has_price_evidence(self.store, owner, pid, at=now())
                            )
                            hours_urls = (
                                place_official_urls(place_obj)
                                if (self.pages is not None and is_non_noise and not has_hours)
                                else []
                            )
                            price_urls = (
                                place_official_urls(place_obj, extra_urls=place_verified_hours_urls(self.store, owner, pid, at=now()))
                                if (self.pages is not None and is_non_noise and need_price)
                                else []
                            )
                            fetch_hours = bool(not has_hours and hours_urls)
                            fetch_price = bool(need_price and price_urls)
                            urls = hours_urls if fetch_hours and not fetch_price else (
                                price_urls if fetch_price and not fetch_hours else
                                place_official_urls(place_obj, extra_urls=place_verified_hours_urls(self.store, owner, pid, at=now()))
                            )
                            hours_note = None
                            price_note = None
                            if fetch_hours or fetch_price:
                                if fetch_price and pid:
                                    price_checked_places.add(pid)
                                hours_note, price_note = await self._self_fetch_place_page(
                                    owner, candidate, place_obj, day["date"], block,
                                    opening_target, target, urls, page_cache,
                                    need_hours=fetch_hours, need_price=fetch_price,
                                )
                            if has_hours:
                                note = dict(target=opening_target, fact="opening_hours", status="sourced",
                                            reason="Current web evidence verifies opening_hours for this exact branch.")
                                if price_note is not None:
                                    if price_note["status"] == "sourced":
                                        note.update(price_status="sourced", price_url=price_note["url"],
                                                    price_excerpt=price_note["quote"], price_evidence_id=price_note["evidence_id"])
                                    else:
                                        note.update(price_status="unavailable", price_reason=price_note["reason"])
                                notes.append(note)
                            elif hours_note is not None:
                                notes.append(hours_note)
                            else:
                                notes.append(dict(target=opening_target, fact="opening_hours", status="unverified",
                                                  reason=OPENING_HOURS_REMEDY_REASON,
                                                  record=opening_hours_record(opening_target)))
                            if price_note is not None:
                                notes.append(price_note)
                        booking = bookings.get(block.get("booking")) if block.get("booking") else None
                        needs_ticket = (
                            (booking is not None and booking.get("status") in ("bought", "booked") and booking.get("kind") != "lodging")
                            or "ticket_applicability" in (block.get("critical_facts") or [])
                        )
                        if needs_ticket:
                            from tripwright.checks import evidence_status

                            ticket_target = ticket_applicability_target(
                                block["id"], day["date"], place_id=block.get("place"), draft_id=draft_id,
                            )
                            has_ticket = evidence_status(
                                self.store, owner, block.get("evidence_ids", []),
                                day=day["date"], place=block.get("place"), fact="ticket_applicability",
                                at=now(), binding=snapshot(candidate, target),
                            )
                            if has_ticket:
                                notes.append(dict(target=ticket_target, fact="ticket_applicability", status="sourced",
                                                  reason="Current web evidence verifies ticket_applicability for this exact block."))
                            else:
                                notes.append(dict(target=ticket_target, fact="ticket_applicability", status="unverified",
                                                  reason=TICKET_APPLICABILITY_REMEDY_REASON,
                                                  record=ticket_applicability_record(ticket_target)))
        for kind, node, target in requests:
            retained = []
            for evidence_id in node.get("evidence_ids", []):
                try:
                    old = self.store.get("evidence", owner, evidence_id)
                except ValueError:
                    continue
                if target["fact"] not in old.get("facts", []):
                    retained.append(evidence_id)
            node["evidence_ids"] = retained
            try:
                result = await self.query(owner, kind, {"target": target, "fresh": True}, candidate)
            except ValueError as error:
                result = dict(status="unverified", reason=str(error))
            evidence = result.get("evidence")
            if evidence:
                node["evidence_ids"] = list(dict.fromkeys([*node.get("evidence_ids", []), evidence["id"]]))
            notes.append(dict(target=target, status="sourced" if evidence and evidence["facts"] else "unverified",
                              reason=result.get("reason") or ("Matching fact bound to provider evidence" if evidence and evidence["facts"] else "Provider result does not verify the planned fact")))
        return candidate, notes

    async def aclose(self):
        for provider in (self.transit, self.weather, self.geocode, self.pages):
            close = getattr(provider, "aclose", None)
            if close:
                await close()
