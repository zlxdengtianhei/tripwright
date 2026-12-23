"""Keep a tool's result within the length hosts read whole.

Hosts do not hand a model an MCP tool result of any length (read 2026-12-13):
- Claude Code (2.1.51 and later) saves a text result over 50,000 characters to a file and gives the model a path and a
  2 KB preview; a host without a file-reading tool then sees only the preview.
- Gemini CLI keeps the first 8,000 and the last 32,000 characters of a result over 40,000 and drops the middle.
- claude.ai documents about 150,000 characters; ChatGPT documents no number.

A `turn` result averaged about 36,000 characters on a measured trip, and its longest came to 48,635, so a longer trip
would pass the first two limits. `fit` leaves a result that fits as it is, character for character. A longer one loses
its least useful parts first, in four stages, each shortening said in `trimmed` at the head of the result with how to
get what was left out; it stops as soon as the result fits.
1. Copies and prose (a `turn`): the pairs of preferences with no order set, written as groups (nothing is lost); the
   text of an entry consider.entries also carries; pack.markdown; catalog row texts cut to 32, then 20 characters (every
   id stays); records and pack.meta.required, which state(view='ledger') and state(view='graph') give again. A `state`
   result first loses `checks`, unless it is a pack (view='pack'), whose checks are what its checker reads.
2. Every other list, the largest first, from its end; catalog rows go into catalog.omitted, counted by kind, and the ids
   of recall.found entries left out are named with the call that fetches them. Text (recall.use and the mark on an
   entry pushed cut, with the call that fetches it whole) is never shortened.
3. The user's requirements, consider.entries, from the end, counted in consider.more. A requirement the host does not see
   is one it does not apply, so nothing but stage 4 goes after them.
4. The hard nodes, the questions to ask and the first part's material.
"""
from __future__ import annotations

import os
import re
from collections import Counter
from typing import Any, Callable

import pydantic_core

TEXT_LIMIT = 40_000  # characters of a result's JSON text: the lowest documented host limit above (Gemini CLI)
SMALLEST = 2_000  # a TRIPWRIGHT_TOOL_TEXT_LIMIT below this, or not a whole number, means TEXT_LIMIT
NOTE = ("This result was longer than hosts read whole ({limit} characters), so the parts below were shortened; "
        "nothing else was. Each says how to get what was left out.")
LAST = ("hard_nodes", "ask", "opening_material", "first_part")  # stage 4
KEPT = {("page_cue",), ("consider",), ("recall", "catalog", "omitted"), ("trimmed",), ("trips",), ("tell_user",), ("ask_user",), ("verify_todo",),
        ("second_part",), ("must_include",), ("not_read",)} | {(name,) for name in LAST}  # stage 2 leaves these

Note = dict  # {part, how: a template with {n}, n}
Step = Callable[[dict], "tuple[dict, Note | None]"]


def limit() -> int:
    """TEXT_LIMIT, or TRIPWRIGHT_TOOL_TEXT_LIMIT when the deployment sets a whole number of at least SMALLEST."""
    value = os.environ.get("TRIPWRIGHT_TOOL_TEXT_LIMIT", "").strip()
    return int(value) if re.fullmatch(r"[0-9]+", value) and int(value) >= SMALLEST else TEXT_LIMIT


def size(result: Any) -> int:
    """Characters of the text a host gets: the same compact JSON as adapters.mcp.compact."""
    return len(pydantic_core.to_json(result, fallback=str).decode())


def fit(tool: str, result: Any, budget: int | None = None) -> Any:
    """`result` within `budget` characters (`limit()` by default): as it is when it fits, else shortened as the module
    says, with `trimmed` first; never longer than it was."""
    budget = limit() if budget is None else budget
    if not isinstance(result, dict) or size(result) <= budget:
        return result
    if tool == "result" and result.get("status") == "second_part":  # the later half of a turn: shortened as a turn is
        return dict(result, result=fit("turn", result["result"], budget - size(result) + size(result["result"])))
    out, notes = result, {}
    # stage 1 runs each step once; stages 2-4 run their one step until it has nothing left to cut
    for steps, repeat in ((FIRST.get(tool, ()), False), ((ordinary,), True), ((requirements,), True), ((last,), True)):
        for step in steps:
            while True:
                out, note = step(out)
                if note is None:
                    break
                merge(notes, note)
                shown = headed(out, notes, budget)
                if size(shown) <= budget:
                    return shown
                if not repeat:
                    break
    if not notes:
        return result
    shown = headed(out, notes, budget)
    return shown if size(shown) < size(result) else result


def merge(notes: dict, note: Note) -> None:
    """One line per part and kind of cut, so `trimmed` does not grow with each cut: a part cut again adds its count to
    the line it has, and the ends of ordinary lists share one line that names each list."""
    if note.get("lists"):
        lists = dict(notes.get("lists", {}).get("lists", {}))
        for path, n in note["lists"].items():
            lists[path] = lists.get(path, 0) + n
        notes["lists"] = dict(note, lists=lists)
        return
    if note.get("slot"):
        notes[(note["part"], note["slot"])] = note
        return
    key = (note["part"], note["how"])
    if key in notes and note.get("n") is not None:
        # a later cut takes the entries before those cut earlier: its ids go first, so they stay in the list's order
        notes[key] = dict(note, n=notes[key]["n"] + note["n"], ids=note.get("ids", []) + notes[key].get("ids", []))
    else:
        notes[key] = note


def headed(result: dict, notes: dict, budget: int) -> dict:
    parts = [dict(part=", ".join(f"{path} ({n})" for path, n in note["lists"].items()) if note.get("lists") else note["part"],
                  how=note["how"].format(n=note.get("n"), ids="[" + ", ".join(f"'{id}'" for id in note.get("ids", [])) + "]"))
             for note in notes.values()]
    return dict(trimmed=dict(note=NOTE.format(limit=budget), parts=parts),
                **{key: value for key, value in result.items() if key != "trimmed"})


def at(result: Any, *path: str) -> Any:
    value: Any = result
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def put(result: dict, path: tuple[str, ...], value: Any) -> dict:
    """A copy of `result` with `path` set to `value` (the dicts along the path copied, nothing else)."""
    head, *rest = path
    return dict(result, **{head: put(result.get(head) or {}, tuple(rest), value) if rest else value})


def _peel_cliques(component: set[str], edges: set[frozenset[str]]) -> list:
    """Decompose a non-complete component into edge-disjoint cliques of size >= 4 plus remaining pairs, losslessly."""
    adj: dict[str, set[str]] = {node: set() for node in component}
    remaining: set[frozenset[str]] = set()
    for edge in edges:
        if edge <= component:
            first, second = tuple(edge)
            adj[first].add(second)
            adj[second].add(first)
            remaining.add(edge)

    def grow(seed: str) -> list[str]:
        clique = [seed]
        pool = set(adj[seed])
        while pool:
            nxt = min(pool, key=lambda node: (-len(adj[node] & pool), -len(adj[node]), node))
            clique.append(nxt)
            pool &= adj[nxt]
        return clique

    out: list = []
    while len(remaining) >= 6:  # a clique of 4+ nodes needs at least 6 edges
        candidates = sorted((node for node, nbrs in adj.items() if len(nbrs) >= 3),
                            key=lambda node: (-len(adj[node]), node))
        clique = next((found for seed in candidates if len(found := grow(seed)) >= 4), None)
        if clique is None:
            break
        clique.sort()
        out.append(dict(among=clique))
        for idx, first in enumerate(clique):
            for second in clique[idx + 1:]:
                adj[first].discard(second)
                adj[second].discard(first)
                remaining.discard(frozenset((first, second)))
    out.extend(sorted(sorted(edge) for edge in remaining))
    return out


def groups(pairs: list) -> list:
    """The unordered pairs, losslessly: complete components of 3+ ids or edge-disjoint cliques of 4+ ids inside larger
    components as {"among": ids}, and every remaining pair as [id, id]."""
    edges = {frozenset(pair) for pair in pairs if isinstance(pair, (list, tuple)) and len(set(pair)) == 2}
    linked: dict[str, set[str]] = {}
    for edge in edges:
        first, second = sorted(edge)
        linked.setdefault(first, set()).add(second)
        linked.setdefault(second, set()).add(first)
    out, seen = [], set()
    for start in sorted(linked):
        if start in seen:
            continue
        component, todo = set(), [start]
        while todo:
            node = todo.pop()
            if node not in component:
                component.add(node)
                todo += sorted(linked[node] - component)
        seen |= component
        ids = sorted(component)
        inner = sorted((sorted(edge) for edge in edges if edge <= component))
        if len(ids) > 2 and len(inner) == len(ids) * (len(ids) - 1) // 2:
            out.append(dict(among=ids))
        elif len(ids) >= 4 and len(inner) >= 6:
            out.extend(_peel_cliques(component, edges))
        else:
            out.extend(inner)
    return out


def _is_unset_order(order: Any) -> bool:
    if not isinstance(order, dict) or order.get("status") != "none":
        return False
    between = order.get("between")
    return isinstance(between, (list, tuple)) and len(set(between)) == 2


def unordered_pairs(result: dict) -> tuple[dict, Note | None]:
    orders = at(result, "pack", "meta", "orders")
    if not isinstance(orders, list) or not any(_is_unset_order(order) for order in orders):
        return result, None
    unset = [order["between"] for order in orders if _is_unset_order(order)]
    kept = [order for order in orders if not _is_unset_order(order)]
    meta = dict(at(result, "pack", "meta"), orders=kept, orders_unset=groups(unset))
    return put(result, ("pack", "meta"), meta), dict(
        part="pack.meta.orders", n=len(unset),
        how="the {n} pairs with no order set are in pack.meta.orders_unset: {{among: ids}} means every pair of those ids has "
            "none, [id, id] one pair; pairs the user ordered stay in pack.meta.orders")


def item_texts(result: dict) -> tuple[dict, Note | None]:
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
        part="records.items", n=dropped, how="{n} entries without their text: consider.entries carries the same entries with their text")


def prose(path: tuple[str, ...], how: str) -> Step:
    """`path` left out."""
    def step(result: dict) -> tuple[dict, Note | None]:
        if not at(result, *path):
            return result, None
        return put(result, path, None), dict(part=".".join(path), how=how)
    return step


def row_texts(width: int) -> Step:
    """Each catalog row's text cut to `width` characters; the id and kind stay, so no entry leaves the catalog."""
    def step(result: dict) -> tuple[dict, Note | None]:
        lines = at(result, "recall", "catalog", "lines")
        if not isinstance(lines, list):
            return result, None
        shorter = []
        for line in lines:
            parts = str(line).split("|", 2)
            if len(parts) == 3:
                rest = parts[2].rsplit(" +", 1)
                merged = f" +{rest[1]}" if len(rest) == 2 and rest[1].isdigit() else ""
                text = rest[0] if merged else parts[2]
                if len(text) > width:  # the text alone, so a row ending in +n never comes out longer
                    line = f"{parts[0]}|{parts[1]}|{text[:width - 1]}…{merged}"
            shorter.append(line)
        if shorter == lines:
            return result, None
        return put(result, ("recall", "catalog", "lines"), shorter), dict(
            part="recall.catalog.lines", slot="row_texts",
            how=f"each row's text cut to {width} characters; every row is still listed, "
                "query(kind='saved', arguments={{ids:[…]}}) fetches an entry whole")
    return step


def ledger_copies(result: dict) -> tuple[dict, Note | None]:
    parts = [path for path in (("records",), ("pack", "meta", "required")) if at(result, *path)]
    if not parts:
        return result, None
    for path in parts:
        result = put(result, path, None)
    return result, dict(part=", ".join(".".join(path) for path in parts),
                        how="left out: state(view='ledger') lists the entries and decisions in force, state(view='graph') their links; "
                            "consider carries the entries this message must weigh")


def checks(result: dict) -> tuple[dict, Note | None]:
    if not result.get("checks") or "candidate" in result:  # a pack's checks are what its checker reads: stage 2 at most
        return result, None
    return dict(result, checks=None), dict(
        part="checks", how="left out: this version's own check results (no smaller view returns them; reading the plan does "
                           "not need them, and a change proposed now comes back with its own checks)")


def largest(result: dict, roots: set[str] | None) -> tuple[str, ...] | None:
    """The path of the largest non-empty list: under the top-level names `roots` when given, else anywhere but KEPT."""
    best: tuple[int, tuple[str, ...]] | None = None

    def walk(value: Any, path: tuple[str, ...]):
        nonlocal best
        if roots is None and path in KEPT:
            return
        if isinstance(value, dict):
            for key, inner in value.items():
                if path or roots is None or key in roots:
                    walk(inner, path + (str(key),))
        elif isinstance(value, list) and value and path:
            weight = size(value)
            if best is None or weight > best[0]:
                best = (weight, path)

    walk(result, ())
    return best[1] if best else None


def _unset_pair_count(entries: list) -> int:
    total = 0
    for item in entries:
        if isinstance(item, dict) and isinstance(item.get("among"), list):
            size_n = len(item["among"])
            total += size_n * (size_n - 1) // 2
        else:
            total += 1
    return total


def cut_list(result: dict, path: tuple[str, ...]) -> tuple[dict, Note]:
    items = at(result, *path)
    cut = max(1, len(items) // 2)
    gone = items[-cut:]
    count = _unset_pair_count(gone) if path == ("pack", "meta", "orders_unset") else cut
    return put(result, path, items[:-cut]), dict(
        part=".".join(path), lists={".".join(path): count},
        how="the last items of each list named (how many in brackets) were left out; ask for that part on its own "
            "(state(view='day', date=…) for a day, query with offset for a list)")


def catalog_rows(result: dict) -> tuple[dict, Note | None]:
    """The last quarter of the catalog's rows (at least one), counted in catalog.omitted by kind."""
    lines = at(result, "recall", "catalog", "lines")
    if not isinstance(lines, list) or not lines:
        return result, None
    cut = max(1, len(lines) // 4)
    kept, gone = lines[:-cut], lines[-cut:]
    kinds = Counter(str(line).split("|")[1] if str(line).count("|") >= 2 else "entry" for line in gone)
    omitted = [dict(item) if isinstance(item, dict) else item for item in (at(result, "recall", "catalog", "omitted") or [])]
    by_kind = {item["list"]: item for item in omitted if isinstance(item, dict) and item.get("trimmed") and "list" in item}
    for kind, n in sorted(kinds.items()):
        if kind in by_kind:
            by_kind[kind]["n"] = int(by_kind[kind].get("n") or 0) + n
        else:
            entry = dict(list=kind, n=n, trimmed=True)
            omitted.append(entry)
            by_kind[kind] = entry
    catalog = dict(at(result, "recall", "catalog"), lines=kept, omitted=omitted)
    return put(result, ("recall", "catalog"), catalog), dict(
        part="recall.catalog.lines", n=len(gone), how="the last {n} rows are counted in recall.catalog.omitted (marked trimmed); "
                                                      "query(kind='saved', arguments={{list: '<kind>'}}) lists a kind's rows")


def found_entries(result: dict) -> tuple[dict, Note | None]:
    """The last half of recall.found (at least one). Their ids go into the note with the call that fetches them whole:
    these are the entries that best match the message, some pushed cut (marked so, and named in recall.use), and the
    catalog rows that also list them may be gone by now."""
    found = at(result, "recall", "found")
    if not isinstance(found, list) or not found:
        return result, None
    cut = max(1, len(found) // 2)
    gone = [entry["id"] for entry in found[-cut:] if isinstance(entry, dict) and entry.get("id")]
    return put(result, ("recall", "found"), found[:-cut]), dict(
        part="recall.found", n=cut, ids=gone,
        how="the last {n} entries left out; query(kind='saved', arguments={{ids:{ids}}}) fetches them whole")


def ordinary(result: dict) -> tuple[dict, Note | None]:
    """Stage 2: the end of the largest list that is neither a requirement nor a stage-4 block."""
    path = largest(result, None)
    if path is None:
        return result, None
    if path == ("recall", "found"):
        return found_entries(result)
    return catalog_rows(result) if path == ("recall", "catalog", "lines") else cut_list(result, path)


def requirements(result: dict) -> tuple[dict, Note | None]:
    """Stage 3: the last quarter of consider.entries (at least one): consider ranks them, so the last weigh least."""
    entries = at(result, "consider", "entries")
    if not isinstance(entries, list) or not entries:
        return result, None
    cut = max(1, len(entries) // 4)
    more = int(at(result, "consider", "more") or 0) + cut
    considered = dict(at(result, "consider"), entries=entries[:-cut], more=more)
    return put(result, ("consider",), considered), dict(
        part="consider.entries", n=cut, how="the last {n} entries are counted in consider.more; state(view='memory') lists them all")


def last(result: dict) -> tuple[dict, Note | None]:
    """Stage 4: the end of the largest list of LAST."""
    path = largest(result, set(LAST))
    return (result, None) if path is None else cut_list(result, path)


def propose_duplicates(result: dict) -> tuple[dict, Note | None]:
    """Drop keys inside checks that already appear verbatim at top level of a propose response."""
    chk = result.get("checks")
    if not isinstance(chk, dict):
        return result, None
    dup_keys = [k for k in ("possible_contradictions", "usages", "crowding") if k in chk and k in result]
    if not dup_keys:
        return result, None
    cleaned = {k: v for k, v in chk.items() if k not in dup_keys}
    return dict(result, checks=cleaned), dict(
        part=", ".join(f"checks.{k}" for k in dup_keys),
        how="duplicates of top-level keys of the same name (nothing lost)",
    )


def propose_redundant_checks(result: dict) -> tuple[dict, Note | None]:
    """Drop checks.applicable_items and the full checks.checks list on huge proposals while keeping
    checks.unverified, checks.conflicts, and top-level tell_user.verify / ask_user.verify intact."""
    chk = result.get("checks")
    if not isinstance(chk, dict):
        return result, None
    drop = [k for k in ("applicable_items", "checks") if chk.get(k)]
    if not drop:
        return result, None
    cleaned = {k: v for k, v in chk.items() if k not in drop}
    return dict(result, checks=cleaned), dict(
        part=", ".join(f"checks.{k}" for k in drop),
        how="left out to keep verify calls and unverified facts whole; state(view='pack', draft_id=…) holds the complete checks and state(view='ledger') the items",
    )


def propose_check_records(result: dict) -> tuple[dict, Note | None]:
    """When tell_user.verify or ask_user.verify already lists the copyable web_evidence calls at the head
    of the propose response, drop duplicate `record`/`reason` blobs from checks.unverified."""
    chk = result.get("checks")
    if not isinstance(chk, dict) or not isinstance(chk.get("unverified"), list):
        return result, None
    box_name = "tell_user" if isinstance((result.get("tell_user") or {}).get("verify"), list) else (
        "ask_user" if isinstance((result.get("ask_user") or {}).get("verify"), list) else None
    )
    if not box_name:
        return result, None
    covered = {item.get("id") for item in result[box_name]["verify"] if isinstance(item, dict) and item.get("id")}
    if not covered:
        return result, None
    changed = 0
    shorter = []
    for item in chk["unverified"]:
        if isinstance(item, dict) and item.get("id") in covered and ("record" in item or "reason" in item):
            shorter.append({k: v for k, v in item.items() if k not in ("record", "reason")})
            changed += 1
        else:
            shorter.append(item)
    if not changed:
        return result, None
    cleaned = dict(chk, unverified=shorter)
    return dict(result, checks=cleaned), dict(
        part="checks.unverified[].record",
        n=changed,
        how=f"the {{n}} copyable verification call(s) stay intact in {box_name}.verify at the start of this result",
    )


FIRST: dict[str, tuple[Step, ...]] = dict(
    turn=(unordered_pairs, item_texts,
          prose(("pack", "markdown"), "left out: the pack in prose; pack.meta and consider carry the same records"),
          row_texts(32), row_texts(20), ledger_copies),
    propose=(propose_duplicates, propose_redundant_checks, propose_check_records),
    state=(checks,),
)
