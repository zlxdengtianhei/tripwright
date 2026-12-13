"""Keep a tool's result within the length hosts read whole.

Hosts do not hand a model an MCP tool result of any length (read 2026-12-13):
- Claude Code (2.1.51 and later) saves a text result over 50,000 characters to a file and gives the model a path and a
  2 KB preview; a host without a file-reading tool then sees only the preview.
- Gemini CLI keeps the first 8,000 and the last 32,000 characters of a result over 40,000 and drops the middle.
- claude.ai documents about 150,000 characters; ChatGPT documents no number.

A `turn` result averaged about 36,000 characters on a measured trip, and its longest came to 48,635, so a longer trip
would pass the first two limits. `fit` leaves a result that fits as it is, character for character. A longer one loses
its least useful parts first, each shortening said in `trimmed` at the head of the result with how to get what was left
out:
1. pack.meta.orders: the pairs with no order set become [id, id] pairs (nothing is lost);
2. records.items: the text of an entry that consider.entries also carries (the same text, still there);
3. pack.markdown: the pack in prose; pack.meta and consider carry the same records;
4. recall.catalog.lines: each row's text cut to 32, then 20 characters (every id stays: the host still picks and fetches);
5. records (the ledger as it stands, for linking what the host records) and pack.meta.required (ids consider carries):
   state(view='ledger') and state(view='graph') give the same;
6. recall.catalog.lines, from the end: counted in catalog.omitted by kind, for query(kind='saved', arguments={list});
7. consider.entries, from the end: counted in consider.more, for state(view='memory').
The user's requirements (consider) go last: a requirement the host does not see is one it does not apply. A `state`
result loses `checks` (the version's own check results) first. Whatever is still too long loses the end of its largest
list, said the same way; the hard nodes, the questions to ask and the first part's material go last of all.
"""
from __future__ import annotations

import os
from collections import Counter
from typing import Any, Callable

import pydantic_core

TEXT_LIMIT = 40_000  # characters of a result's JSON text: the lowest documented host limit above (Gemini CLI)
NOTE = ("This result was longer than hosts read whole ({limit} characters), so the parts below were shortened; "
        "nothing else was. Each says how to get what was left out.")


def limit() -> int:
    """TEXT_LIMIT, or TRIPWRIGHT_TOOL_TEXT_LIMIT when the deployment sets it (a host that reads more, or less)."""
    value = os.environ.get("TRIPWRIGHT_TOOL_TEXT_LIMIT", "").strip()
    return int(value) if value.isdigit() and int(value) >= 2_000 else TEXT_LIMIT


def size(result: Any) -> int:
    """Characters of the text a host gets: the same compact JSON as adapters.mcp.compact."""
    return len(pydantic_core.to_json(result, fallback=str).decode())


def fit(tool: str, result: Any, budget: int | None = None) -> Any:
    """`result` within `budget` characters (`limit()` by default): as it is when it fits, else shortened as the module
    says, with `trimmed` first."""
    budget = limit() if budget is None else budget
    if not isinstance(result, dict) or size(result) <= budget:
        return result
    out, notes = result, []
    for step in STEPS.get(tool, ()) + (largest_list,) * 40:
        out, note = step(out)
        if note:
            notes.append(note)
        shown = headed(out, notes, budget)
        if size(shown) <= budget:
            return shown
    # still too long (its length is in text, not lists): what was cut is said, unless that came out longer
    shown = headed(out, notes, budget)
    return shown if size(shown) < size(result) else result


def headed(result: dict, notes: list[dict], budget: int) -> dict:
    return dict(trimmed=dict(note=NOTE.format(limit=budget), parts=notes),
                **{key: value for key, value in result.items() if key != "trimmed"})


def at(result: dict, *path: str) -> Any:
    value: Any = result
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def put(result: dict, path: tuple[str, ...], value: Any) -> dict:
    """A copy of `result` with `path` set to `value` (the dicts along the path copied, nothing else)."""
    head, *rest = path
    return dict(result, **{head: put(result.get(head) or {}, tuple(rest), value) if rest else value})


def unordered_pairs(result: dict) -> tuple[dict, dict | None]:
    orders = at(result, "pack", "meta", "orders")
    if not isinstance(orders, list) or not any(isinstance(order, dict) and order.get("status") == "none" for order in orders):
        return result, None
    unset = [order["between"] for order in orders if isinstance(order, dict) and order.get("status") == "none"]
    kept = [order for order in orders if not (isinstance(order, dict) and order.get("status") == "none")]
    meta = dict(at(result, "pack", "meta"), orders=kept, orders_unset=unset)
    return put(result, ("pack", "meta"), meta), dict(
        part="pack.meta.orders", how=f"the {len(unset)} pairs with no order set are listed as [id, id] in pack.meta.orders_unset "
                                     "(status none, no order); pairs the user ordered stay in pack.meta.orders")


def item_texts(result: dict) -> tuple[dict, dict | None]:
    items, entries = at(result, "records", "items"), at(result, "consider", "entries")
    if not isinstance(items, list) or not isinstance(entries, list):
        return result, None
    held = {entry.get("id") for entry in entries if isinstance(entry, dict)}
    shorter = [{key: value for key, value in item.items() if key != "text"} if isinstance(item, dict) and item.get("id") in held
               and "text" in item else item for item in items]
    dropped = sum(1 for old, new in zip(items, shorter) if old is not new)
    if not dropped:
        return result, None
    return put(result, ("records", "items"), shorter), dict(
        part="records.items", how=f"{dropped} entries without their text: consider.entries carries the same entries with their text")


def pack_prose(result: dict) -> tuple[dict, dict | None]:
    if not at(result, "pack", "markdown"):
        return result, None
    return put(result, ("pack", "markdown"), None), dict(
        part="pack.markdown", how="left out: the pack in prose; pack.meta and consider carry the same records")


def row_texts(width: int) -> Callable[[dict], tuple[dict, dict | None]]:
    """Each catalog row's text cut to `width` characters; the id and kind stay, so no entry leaves the catalog."""
    def step(result: dict) -> tuple[dict, dict | None]:
        lines = at(result, "recall", "catalog", "lines")
        if not isinstance(lines, list):
            return result, None
        shorter = []
        for line in lines:
            parts = str(line).split("|", 2)
            if len(parts) == 3 and len(parts[2]) > width:
                rest = parts[2].rsplit(" +", 1)
                merged = f" +{rest[1]}" if len(rest) == 2 and rest[1].isdigit() else ""
                text = rest[0] if merged else parts[2]
                line = f"{parts[0]}|{parts[1]}|{text[:width - 1]}…{merged}"
            shorter.append(line)
        if shorter == lines:
            return result, None
        return put(result, ("recall", "catalog", "lines"), shorter), dict(
            part="recall.catalog.lines", how=f"each row's text cut to {width} characters; every row is still listed, "
                                             "query(kind='saved', arguments={ids:[…]}) fetches an entry whole")
    return step


def ledger_copies(result: dict) -> tuple[dict, dict | None]:
    parts = [path for path in (("records",), ("pack", "meta", "required")) if at(result, *path)]
    if not parts:
        return result, None
    for path in parts:
        result = put(result, path, None)
    return result, dict(part=", ".join(".".join(path) for path in parts),
                        how="left out: state(view='ledger') lists the entries and decisions in force, state(view='graph') their links; "
                            "consider carries the entries this message must weigh")


def catalog_rows(result: dict) -> tuple[dict, dict | None]:
    """The last quarter of the catalog's rows (at least one), counted in catalog.omitted by kind."""
    lines = at(result, "recall", "catalog", "lines")
    if not isinstance(lines, list) or not lines:
        return result, None
    cut = max(1, len(lines) // 4)
    kept, gone = lines[:-cut], lines[-cut:]
    kinds = Counter(str(line).split("|")[1] if str(line).count("|") >= 2 else "entry" for line in gone)
    omitted = list(at(result, "recall", "catalog", "omitted") or [])
    omitted += [dict(list=kind, n=n, trimmed=True) for kind, n in kinds.items()]
    catalog = dict(at(result, "recall", "catalog"), lines=kept, omitted=omitted)
    return put(result, ("recall", "catalog"), catalog), dict(
        part="recall.catalog.lines", how=f"the last {len(gone)} rows are counted in recall.catalog.omitted (marked trimmed); "
                                         "query(kind='saved', arguments={list: '<kind>'}) lists a kind's rows")


def consider_entries(result: dict) -> tuple[dict, dict | None]:
    """The last quarter of consider.entries (at least one): consider ranks them, so the last weigh least."""
    entries = at(result, "consider", "entries")
    if not isinstance(entries, list) or len(entries) <= 1:
        return result, None
    cut = max(1, len(entries) // 4)
    more = int(at(result, "consider", "more") or 0) + cut
    considered = dict(at(result, "consider"), entries=entries[:-cut], more=more)
    return put(result, ("consider",), considered), dict(
        part="consider.entries", how=f"the last {cut} entries are counted in consider.more; state(view='memory') lists them all")


def checks(result: dict) -> tuple[dict, dict | None]:
    if not result.get("checks"):
        return result, None
    return dict(result, checks=None), dict(
        part="checks", how="left out: the version's own check results; state(view='day', date=YYYY-MM-DD) reads one day of the plan")


def largest_list(result: dict) -> tuple[dict, dict | None]:
    """The end of the largest list anywhere in `result` (half of it, at least one item), said with its path."""
    best: tuple[int, tuple[str, ...]] | None = None

    def walk(value: Any, path: tuple[str, ...]):
        nonlocal best
        if isinstance(value, dict):
            for key, inner in value.items():
                if key != "trimmed":
                    walk(inner, path + (str(key),))
        elif isinstance(value, list) and value:
            weight = size(value)
            if best is None or weight > best[0]:
                best = (weight, path)

    walk(result, ())
    if best is None or not best[1]:
        return result, None
    if best[1][0] in LAST:
        # a list outside LAST that is still there goes first, however small
        others: list[tuple[int, tuple[str, ...]]] = []

        def rest(value: Any, path: tuple[str, ...]):
            if isinstance(value, dict):
                for key, inner in value.items():
                    if key != "trimmed" and not (not path and key in LAST):
                        rest(inner, path + (str(key),))
            elif isinstance(value, list) and value:
                others.append((size(value), path))

        rest(result, ())
        if others:
            best = max(others)
    items = at(result, *best[1])
    cut = max(1, len(items) // 2)
    return put(result, best[1], items[:-cut]), dict(
        part=".".join(best[1]), how=f"the last {cut} of {len(items)} items left out; ask for that part on its own "
                                    "(state(view='day', date=…) for a day, query with offset for a list)")


LAST = {"hard_nodes", "ask", "opening_material", "first_part"}  # top-level blocks a generic cut takes last

STEPS: dict[str, tuple[Callable[[dict], tuple[dict, dict | None]], ...]] = dict(
    turn=(unordered_pairs, item_texts, pack_prose, row_texts(32), row_texts(20), ledger_copies, catalog_rows, catalog_rows,
          consider_entries, catalog_rows, consider_entries),
    state=(checks,),
)
