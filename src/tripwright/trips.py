"""Multi-trip catalog and deterministic structured-date checks (no model calls, no intent guessing).

A Tripwright repository holds one folder per trip under `trips/<id>/`, while the SQLite index follows one active trip
at a time. Trip ownership belongs to the host agent (D-35, principle 8):

1. When the repository holds more than one trip, every `turn` returns the compact catalog of all stored trips (id,
   title, start, end, areas, and which one is current).
2. The server obeys explicit `turn(trip=...)` / `turn(new_trip=...)` and never switches trips from free-form message
   text.
3. On writes carrying structured dates (`propose` `plan.start`/`plan.end`, `days[].date`, `bookings[].date`, and
   `bookings[].fares[].date`, or unambiguous full dates with a 4-digit year in a `fare` claim), if the date falls
   outside the current trip and inside another stored trip's date range, the write is guarded deterministically (plan
   refused, fare staged in memory) with a ready-to-run `turn(trip="<id>")` instruction. Yearless or undated claims are
   never guessed and are stored normally.
"""
from __future__ import annotations

import re
from datetime import date as Date
from pathlib import Path
from typing import Any

from tripwright.repo import layout

MONTH_PAT = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_TZ = r"(?:Z|UTC|GMT|CET|CEST|BST|EST|PST|[+-]\d{2}:?\d{2})"
_ISO_DAY = r"(?<!\d)(?<!\d\.)\d{4}(?:-\d{1,2}-\d{1,2}|/\d{1,2}/\d{1,2}|\.\d{1,2}\.\d{1,2})(?!\d|\.\d)"
_FULL_DATE = (
    rf"(?:{_ISO_DAY}"
    rf"|\d{{4}}\s*年\s*\d{{1,2}}\s*月\s*\d{{1,2}}\s*[日号]"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+{MONTH_PAT}\.?,?\s+\d{{4}}(?!(?:\d|-\d{{2}}))"
    rf"|{MONTH_PAT}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}(?!(?:\d|-\d{{2}})))"
)
_STAMP_TIME = rf"{_ISO_DAY}[T\s]\d{{1,2}}:\d{{2}}(?::\d{{2}}(?:\.\d+)?)?(?:\s*{_TZ})?"
_END_CLAUSE = r"(?=$|[,;，；。.)）\]：:])"
# Strip only genuine fetch/lookup timestamps (with seconds, UTC 'Z', or fetch/lookup context words) so departure times
# with a timezone or ISO 'T' (e.g. '2027-04-02 14:30 CEST', '2027-04-02T14:30+02:00') keep their date.
STAMP = re.compile(
    rf"{_ISO_DAY}[T\s]\d{{2}}:\d{{2}}:\d{{2}}(?:\.\d+)?(?:\s*{_TZ})?"
    rf"|{_ISO_DAY}[T\s]\d{{2}}:\d{{2}}\s*Z\b"
    rf"|\b(?:fetched(?:_at)?|checked(?:_at)?|looked\s+up)\s*(?:at|on|[:=])?\s*{_STAMP_TIME}"
    rf"|\b(?:fetched(?:_at)?|checked_at)\s*(?:at|on|[:=])?\s*{_FULL_DATE}"
    rf"|\b(?:checked|looked\s+up)\s*(?:(?:at|on|[:=])\s*{_FULL_DATE}|{_FULL_DATE}{_END_CLAUSE})"
    rf"|{_STAMP_TIME}\s*(?:(?:fetched|looked\s+up)\b|checked{_END_CLAUSE})"
    rf"|{_FULL_DATE}\s*(?:(?:fetched|looked\s+up)\b|checked{_END_CLAUSE})"
    rf"|查(?:询|价|验|看)?(?:时间|于|於)\s*[:：]?\s*(?:{_STAMP_TIME}|{_FULL_DATE})"
    rf"|查(?:询|价)\s*[:：]\s*{_STAMP_TIME}{_END_CLAUSE}"
    rf"|{_STAMP_TIME}\s*查(?:价|询|到|得|过|看|的)?"
    rf"|{_FULL_DATE}\s*查(?:价|询|到|得|过|看|的)?{_END_CLAUSE}",
    re.IGNORECASE,
)
DEADLINE = re.compile(
    rf"(?:在|于|截至|截止到?)?\s*{_FULL_DATE}(?:\s*\d{{1,2}}:\d{{2}})?\s*"
    rf"(?:之?前|以前|为止|截止)\s*(?:可|可以|能|均可|支持|需要|须)?\s*(?:免费|全额|无损)?\s*"
    rf"(?:取消|退订|退款|退改|退|变更|不用付款|无需付款|免付款|付款|支付|扣款)"
    rf"|(?:免费取消|取消|退订|退款|付款|支付|扣款)(?:截止|期限|截至)?(?:至|到|于|为|：|:)\s*{_FULL_DATE}"
    rf"|(?:free cancellation|refundable|cancel(?:lation)?|pay(?:ment)?|no prepayment|charge(?:d)?|due)"
    rf"\s+(?:before|until|by|up to|through|on or before)\s+{_FULL_DATE}"
    rf"|(?:before|until|by)\s+{_FULL_DATE}\s+(?:for\s+)?(?:free cancellation|full refund|cancellation|payment)",
    re.IGNORECASE,
)
ISO_DATE = re.compile(
    r"(?<!\d)(?<!\d\.)(?P<y1>\d{4})(?P<sep>[-/.])(?P<m1>\d{1,2})(?P=sep)(?P<d1>\d{1,2})(?!\d|\.\d)"
    r"(?:\s*(?:至|到|[-–—~]|\.{2}|\bto\b)\s*(?:(?P<y2>\d{4})(?P=sep))?(?:(?P<m2>\d{1,2})(?P=sep))?(?P<d2>\d{1,2})(?!\d|\.\d))?",
    re.IGNORECASE,
)
CN_DATE = re.compile(
    r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})"
    r"(?:"
    r"\s*[日号](?:[^。.\n]{0,18}?(?:至|到|、|和|[-–—~])\s*(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*[日号])?"
    r"|\s*(?:至|到|[-–—~])\s*(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*[日号]"
    r")"
)
MONTHS = {
    name: num for num, names in enumerate((
        ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
        ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
        ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"), ("dec", "december"),
    ), 1) for name in names
}
EN_DMY = re.compile(
    rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?(?:\s*(?:to|[-–—~])\s*(\d{{1,2}})(?:st|nd|rd|th)?)?\s+{MONTH_PAT}\.?,?\s+(\d{{4}})(?!(?:\d|-\d{{2}}))",
    re.IGNORECASE,
)
EN_MDY = re.compile(
    rf"\b{MONTH_PAT}\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:\s*(?:to|[-–—~])\s*(\d{{1,2}})(?:st|nd|rd|th)?)?,?\s+(\d{{4}})(?!(?:\d|-\d{{2}}))",
    re.IGNORECASE,
)
SLUG_YM = re.compile(r"(?<!\d)(20\d{2})-(\d{2})(?!-\d|\d)")


def _safe_date(year: int, month: int, day: int) -> Date | None:
    try:
        return Date(year, month, day)
    except ValueError:
        return None


def _parse_iso(value: Any) -> Date | None:
    if isinstance(value, Date):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        return Date.fromisoformat(value)
    except ValueError:
        return None


def _trip_span(entry: dict[str, Any] | None) -> tuple[Date | None, Date | None]:
    if not entry:
        return None, None
    start = _parse_iso(entry.get("start"))
    end = _parse_iso(entry.get("end")) or start
    if start and end and end >= start:
        return start, end
    return None, None


def catalog(repository, *, current_trip: str | None = None, current_plan: dict | None = None) -> list[dict[str, Any]]:
    """Compact summary of every trip folder under `trips/` in `repository`, overlaid with the active trip's
    in-memory `current_plan` so uncommitted edits are visible immediately."""
    if repository is None:
        return []
    trips_root: Path = repository.root / layout.TRIPS
    entries: dict[str, dict[str, Any]] = {}
    if trips_root.is_dir():
        for folder in sorted(trips_root.iterdir()):
            if not folder.is_dir():
                continue
            trip_file = folder / "trip.yaml"
            if not trip_file.is_file():
                continue
            try:
                meta = layout.parse("trip.yaml", trip_file.read_text(encoding="utf-8")) or {}
            except (OSError, ValueError):
                meta = {}
            trip_id = str(meta.get("id") or folder.name)
            days_dir = folder / "plan" / "days"
            days = sorted(path.stem for path in days_dir.glob("*.yaml")) if days_dir.is_dir() else []
            entries[trip_id] = dict(
                id=trip_id,
                title=meta.get("title"),
                start=str(meta["start"]) if meta.get("start") else (days[0] if days else None),
                end=str(meta["end"]) if meta.get("end") else (days[-1] if days else None),
                areas=list(meta.get("areas") or []),
                current=(trip_id == current_trip),
            )
    if current_trip:
        existing = entries.get(current_trip) or dict(
            id=current_trip, title=None, start=None, end=None, areas=[], current=True
        )
        if current_plan and (current_plan.get("id") in (None, current_trip)):
            days = [str(day["date"]) for day in current_plan.get("days") or [] if isinstance(day, dict) and day.get("date")]
            existing = dict(
                id=current_trip,
                title=current_plan.get("title"),
                start=str(current_plan["start"]) if current_plan.get("start") else (days[0] if days else None),
                end=str(current_plan["end"]) if current_plan.get("end") else (days[-1] if days else None),
                areas=list(current_plan.get("areas") or []),
                current=True,
            )
        else:
            existing = dict(existing, current=True)
        entries[current_trip] = existing
    for trip_id, entry in entries.items():
        entry["current"] = (trip_id == current_trip)
    return sorted(entries.values(), key=lambda item: (item["start"] or item["id"], item["id"]))


def format_list(trips: list[dict[str, Any]], language: str = "zh") -> str:
    """Compact one-line listing of stored trips (ID, title, dates, areas, and current marker)."""
    en = language == "en"
    sep = ", " if en else "，"
    parts = []
    for item in trips:
        span = f"{item['start']}..{item['end']}" if item.get("start") and item.get("end") else (item.get("start") or "")
        areas = "/".join(str(a) for a in (item.get("areas") or []))
        detail = sep.join(filter(None, [item.get("title"), span, areas]))
        mark = (" (current)" if en else "（当前）") if item.get("current") else ""
        if detail:
            parts.append(f"{item['id']} ({detail}){mark}" if en else f"{item['id']}（{detail}）{mark}")
        else:
            parts.append(f"{item['id']}{mark}")
    return ("; " if en else "、").join(parts)


def multi_trip_note(trips: list[dict[str, Any]], current_trip: str | None, language: str = "zh") -> str | None:
    """Factual multi-trip summary for `turn` when more than one trip exists; reads zero user text."""
    if len(trips) <= 1:
        return None
    listed = format_list(trips, language)
    if language == "en":
        return (
            f"Repository has {len(trips)} trips: {listed}. Active trip stays {current_trip} unless you pass "
            f"turn(trip=\"<ID>\"); switch with turn(trip=\"<ID>\") when the user is working on another trip."
        )
    return (
        f"仓里共有 {len(trips)} 趟行程：{listed}。当前行程保持 {current_trip}，服务不会按文字自动切换；"
        f"如用户这轮要查或存的是另一趟，先调 turn(trip=\"<ID>\")。"
    )


def extract_full_dates(text: str | None) -> list[Date]:
    """Deterministically extract only explicit full dates (with a 4-digit year) from `text`.
    Yearless dates (e.g. '04-02', '4月2日') and month-only tokens are intentionally ignored."""
    if not text:
        return []
    cleaned = DEADLINE.sub(" ", STAMP.sub(" ", str(text)))
    dates: set[Date] = set()

    for match in ISO_DATE.finditer(cleaned):
        y1, m1, d1 = int(match["y1"]), int(match["m1"]), int(match["d1"])
        first = _safe_date(y1, m1, d1)
        if first:
            dates.add(first)
            if match["d2"]:
                y2 = int(match["y2"]) if match["y2"] else y1
                m2 = int(match["m2"]) if match["m2"] else m1
                second = _safe_date(y2, m2, int(match["d2"]))
                if second:
                    dates.add(second)

    for match in CN_DATE.finditer(cleaned):
        y1, m1, d1 = int(match[1]), int(match[2]), int(match[3])
        first = _safe_date(y1, m1, d1)
        if first:
            dates.add(first)
            m2_raw = match[4] or match[6]
            d2_raw = match[5] or match[7]
            if d2_raw:
                m2 = int(m2_raw) if m2_raw else m1
                second = _safe_date(y1, m2, int(d2_raw))
                if second:
                    dates.add(second)

    for match in EN_DMY.finditer(cleaned):
        d1, d2, mon, year = int(match[1]), match[2], MONTHS[match[3].casefold()], int(match[4])
        first = _safe_date(year, mon, d1)
        if first:
            dates.add(first)
        if d2:
            second = _safe_date(year, mon, int(d2))
            if second:
                dates.add(second)

    for match in EN_MDY.finditer(cleaned):
        mon, d1, d2, year = MONTHS[match[1].casefold()], int(match[2]), match[3], int(match[4])
        first = _safe_date(year, mon, d1)
        if first:
            dates.add(first)
        if d2:
            second = _safe_date(year, mon, int(d2))
            if second:
                dates.add(second)

    return sorted(dates)


def structured_dates(entries: Any) -> list[Date]:
    """Extract valid YYYY-MM-DD `date` values from Day or Booking dicts (including nested `fares[].date`)."""
    if not isinstance(entries, list):
        return []
    found: set[Date] = set()
    for entry in entries:
        if isinstance(entry, dict):
            parsed = _parse_iso(entry.get("date"))
            if parsed is not None:
                found.add(parsed)
            fares = entry.get("fares")
            if isinstance(fares, list):
                for fare in fares:
                    if isinstance(fare, dict):
                        fare_date = _parse_iso(fare.get("date"))
                        if fare_date is not None:
                            found.add(fare_date)
    return sorted(found)


def plan_dates(plan: Any = None, *, days: Any = None, bookings: Any = None) -> list[Date]:
    """Extract valid YYYY-MM-DD structured travel dates from a full `plan` dict or partial `days`/`bookings` patches
    (`plan.start`, `plan.end`, `days[].date`, `bookings[].date`, and `bookings[].fares[].date`; excludes `due`)."""
    found: set[Date] = set()
    if isinstance(plan, dict):
        for key in ("start", "end"):
            parsed = _parse_iso(plan.get(key))
            if parsed is not None:
                found.add(parsed)
        found.update(structured_dates(plan.get("days")))
        found.update(structured_dates(plan.get("bookings")))
    found.update(structured_dates(days))
    found.update(structured_dates(bookings))
    return sorted(found)


def date_mismatch(
    trips: list[dict[str, Any]],
    current_trip: str | None,
    dates: list[Date],
    *,
    kind: str = "fare",
    current_has_plan: bool = True,
    language: str = "zh",
) -> dict[str, Any] | None:
    """Check whether structured full `dates` fall outside `current_trip` and inside another stored trip's range.

    Returns `None` when `dates` is empty, fits the current trip, or falls inside no other stored trip. Otherwise
    returns `{status, current, target?, matched, dates, say}` naming the matching trip(s) and `turn(trip=...)`.
    """
    if not dates or not trips:
        return None
    cur = next((entry for entry in trips if entry["id"] == current_trip), None)
    cur_start, cur_end = _trip_span(cur)

    if cur_start and cur_end:
        if kind == "fare" and any(cur_start <= d <= cur_end for d in dates):
            return None
        outside = [d for d in dates if not (cur_start <= d <= cur_end)]
    elif kind == "plan" and not current_has_plan and current_trip:
        # Brand-new uncommitted trip: only flag dates that disagree with an explicit YYYY-MM in the trip slug,
        # so creating an intentional overlapping trip remains possible.
        slug_months = {f"{int(m[1]):04d}-{int(m[2]):02d}" for m in SLUG_YM.finditer(current_trip)}
        if not slug_months:
            return None
        outside = [d for d in dates if f"{d:%Y-%m}" not in slug_months]
    else:
        outside = list(dates)

    if not outside:
        return None

    matched_trips: list[dict[str, Any]] = []
    matched_dates: set[Date] = set()
    for entry in trips:
        if entry["id"] == current_trip:
            continue
        estart, eend = _trip_span(entry)
        if estart and eend:
            hits = [d for d in outside if estart <= d <= eend]
            if hits:
                matched_trips.append(entry)
                matched_dates.update(hits)

    if not matched_trips:
        return None

    matched_ids = [entry["id"] for entry in matched_trips]
    unique_dates = sorted(d.isoformat() for d in matched_dates)
    date_str = ", ".join(unique_dates)
    listed = format_list(matched_trips, language)
    en = language == "en"
    target = matched_ids[0] if len(matched_ids) == 1 else None

    if target:
        if kind == "plan":
            say = (
                f"Date {date_str} is outside current trip {current_trip}; this looks like {target} ({listed}). "
                f"Switch with turn(trip=\"{target}\") and retry."
                if en else
                f"日期 {date_str} 不在当前行程 {current_trip} 范围内，这像是 {target}（{listed}），照 turn(trip=\"{target}\") 再来。"
            )
        else:
            say = (
                f"Fare date {date_str} is outside current trip {current_trip}; this looks like {target} ({listed}). "
                f"Held off {current_trip} — switch with turn(trip=\"{target}\") and retry (adopted automatically on switch)."
                if en else
                f"报价日期 {date_str} 不在当前行程 {current_trip} 范围内，这像是 {target}（{listed}），已暂存未写进 {current_trip}；"
                f"照 turn(trip=\"{target}\") 再来（切过去后自动接管）。"
            )
    else:
        if kind == "plan":
            say = (
                f"Date {date_str} is outside current trip {current_trip} and falls inside multiple stored trips ({listed}); "
                f"switch with turn(trip=\"<ID>\") and retry."
                if en else
                f"日期 {date_str} 不在当前行程 {current_trip} 范围内，落在多趟已有行程（{listed}），照 turn(trip=\"<ID>\") 切过去再来。"
            )
        else:
            say = (
                f"Fare date {date_str} is outside current trip {current_trip} and falls inside multiple stored trips ({listed}). "
                f"Held off {current_trip} — switch with turn(trip=\"<ID>\") and retry (adopted automatically on switch)."
                if en else
                f"报价日期 {date_str} 不在当前行程 {current_trip} 范围内，落在多趟已有行程（{listed}），已暂存未写进 {current_trip}；"
                f"照 turn(trip=\"<ID>\") 切过去再来（切过去后自动接管）。"
            )
    return dict(
        status="other" if target else "ambiguous",
        current=current_trip,
        target=target,
        matched=matched_ids,
        dates=unique_dates,
        say=say,
    )


def fare_fits_trip(claim: str | None, entry: dict[str, Any] | None) -> bool:
    """Whether a held session fare's full date(s) fall within `entry`'s committed date range."""
    dates = extract_full_dates(claim)
    start, end = _trip_span(entry)
    return bool(dates and start and end and any(start <= d <= end for d in dates))
