"""The guides of a trip: hand one in, see what was read from it, correct it, delete it, and look something up in it.

What a page says is stored in the trip's own ledger, like a transcript an AI app sends, so the website and every connected
app find the same words. This class keeps the two in step: a page that is corrected or deleted here is corrected or deleted
there.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from tripwright import recall
from tripwright.platform.guides import reading
from tripwright.platform.guides.store import File, Full, GuideStore, Limits, Page
from tripwright.platform.guides.words import clean, pieces
from tripwright.platform.trip_index import TripRecord
from tripwright.platform.trip_workspace import CloudTripWorkspace, WorkspaceError
from tripwright.providers.pages import public_url
from tripwright.site.privacy import OWN_TRIP_BLOCKS, Policy, scan_text
from tripwright.storage import clock

NAME = 120  # characters of a file name that are shown
EDITED = 20_000  # characters a corrected page may have
# These show a page only to people who signed in to them, or only in their app. What they send instead is not the guide.
SIGN_IN_FIRST = re.compile(r"(?:^|[/.@])(?:xiaohongshu\.com|xhslink\.com|douyin\.com|iesdouyin\.com|instagram\.com|facebook\.com|"
                           r"threads\.(?:net|com)|x\.com|twitter\.com|tiktok\.com|weibo\.(?:com|cn))(?=$|[/:?#\s])", re.I)
SHARE_NOTE = 400  # characters: what an app copies along with a link, and not a guide of its own
STATUS = {"trip_full": 409, "account_full": 413, "site_full": 507, "file_too_large": 413}


def refused(code: str, status: int = 0) -> WorkspaceError:
    return WorkspaceError(code.replace("_", " "), code=code, status_code=status or STATUS.get(code, 422))


class Guides:
    def __init__(self, store: GuideStore, workspace: CloudTripWorkspace, limits: Limits = Limits()) -> None:
        self.store, self.workspace, self.limits = store, workspace, limits
        self.on_erase: list[Callable[[str], None]] = []  # called with the ledger before its files go
        self.on_read: list[Callable[[str, list[dict[str, str]]], None]] = []  # called with the ledger and the finds of a page

    # --- whose it is ------------------------------------------------------------------------------------------------------

    def account(self, ledger: str) -> list[str]:
        """The ledgers of the person who has this trip: their limit counts for all their trips."""
        record = self.workspace.index.by_ledger(ledger)
        return [ledger] if record is None else [trip.ledger_key for trip in self.workspace.index.list_for(record.user_id)]

    def _own(self, user_id: str, found: File | Page | None) -> Any:
        record: TripRecord | None = self.workspace.index.by_ledger(found.ledger) if found else None
        if record is None or record.user_id != user_id:
            raise refused("not_found", 404)
        return found

    def file(self, user_id: str, file_id: str) -> File:
        return self._own(user_id, self.store.file(file_id))

    def page(self, user_id: str, page_id: str) -> Page:
        return self._own(user_id, self.store.page(page_id))

    # --- handing in -------------------------------------------------------------------------------------------------------

    def announce(self, user_id: str, trip_id: str, name: str, size: int, *, link: str = "") -> File:
        name = clean(name).replace("\n", " ")[-NAME:] or "?"
        with self.workspace.writing:  # so a trip that is being deleted does not get a file after its files went
            ledger = self.workspace.require_trip(user_id, trip_id).ledger_key
            if size <= 0:
                raise refused("empty")
            if size > self.limits.file:
                raise refused("file_too_large")
            try:
                return self.store.open_file(ledger, name, size, self.limits, self.account(ledger), link=link)
            except Full as full:
                raise refused(full.code) from None

    def add_text(self, user_id: str, trip_id: str, text: str) -> File:
        """Text that somebody copied. A link on its own, also with the few words an app adds when it is shared, is a link."""
        text = clean(text)
        links = re.findall(r"https?://[^\s，。）】]+", text)
        if links and (text == links[0] or len(text) < SHARE_NOTE and SIGN_IN_FIRST.search(links[0])):
            return self.add_link(user_id, trip_id, links[0])
        words = text.encode()
        file = self.announce(user_id, trip_id, text.split("\n")[0][:40], len(words))
        self.store.original(file).write_bytes(words)
        self.complete(file)
        return file

    def add_link(self, user_id: str, trip_id: str, link: str) -> File:
        link = link.strip()
        try:
            host, _ = public_url(link)
        except ValueError:
            raise refused("link_invalid") from None
        if "@" in urlsplit(link).netloc:  # a name and a password
            raise refused("link_invalid")
        if SIGN_IN_FIRST.search(host):
            raise refused("link_needs_sign_in")
        file = self.announce(user_id, trip_id, host + urlsplit(link).path.rstrip("/").replace("/", " · "), 1, link=link[:2000])
        self.complete(file)
        return file

    def complete(self, file: File) -> None:
        """Every byte is here; the worker takes it from now on."""
        self.store.change_file(file, state="unpacking")

    # --- what the traveler sees ---------------------------------------------------------------------------------------------

    def overview(self, user_id: str, trip_id: str, *, view: str = "") -> dict[str, Any]:
        ledger = self.workspace.require_trip(user_id, trip_id).ledger_key
        files, pages = self.store.files(ledger), self.store.pages(ledger)  # in this order: a file that ends in between has pages
        shown_files = [_shown_file(file, [page for page in pages if page.file == file.id]) for file in files]
        if view == "status":  # the list polling: only the progress of each file, no page texts or finds
            return {"files": [{key: item[key] for key in ("id", "name", "state", "pages_total", "pages_done", "error")}
                              for item in shown_files]}
        used = uses(self.workspace.service.versions.current(ledger).get("plan") or {})
        account = self.store.taken(self.account(ledger))
        return {
            "files": shown_files,
            "pages": [self.shown(page, used) for page in pages],
            "limits": {"file_bytes": self.limits.file, "piece_bytes": self.limits.piece, "trip_pages": self.limits.trip_pages,
                       "trip_pages_left": max(0, self.limits.trip_pages - len(pages)), "account_bytes": self.limits.account,
                       "account_bytes_left": max(0, self.limits.account - account)},
        }

    def shown(self, page: Page, used: Callable[[str, dict[str, str]], list[dict[str, Any]]] | None = None) -> dict[str, Any]:
        used = used or uses(self.workspace.service.versions.current(page.ledger).get("plan") or {})
        finds = [{"id": f"{page.id}.{number}", **find} for number, find in enumerate(page.finds, 1)]
        return {"id": page.id, "file": page.file, "n": page.n, "name": page.name, "unit": page.unit, "state": page.state,
                "error": page.error or None, "image": f"/api/v1/guides/pages/{page.id}/image" if self.store.picture(page).is_file() else None,
                "text": page.text or "", "edited": page.edited,
                "finds": [{**find, "stops": used(find["id"], find)} for find in finds]}

    # --- what the traveler changes ------------------------------------------------------------------------------------------

    def retry(self, user_id: str, page_id: str) -> dict[str, Any]:
        page = self.page(user_id, page_id)
        if page.state != "failed":
            raise refused("not_failed", 409)
        if page.text is None and not page.slices:
            raise refused("picture_gone", 409)
        self.store.ask_again(page)
        return self.shown(self.page(user_id, page_id))

    def edit(self, user_id: str, page_id: str, text: str) -> dict[str, Any]:
        """The traveler's own version of what the page says. Finds that are no longer in it go at once; new ones follow."""
        text = clean(text)
        if len(text) > EDITED:
            raise refused("text_too_long")
        if scan_text(text, Policy(blocks=OWN_TRIP_BLOCKS)):
            raise refused("privacy_blocked")
        with self.workspace.writing:
            page = self.page(user_id, page_id)
            self.store.end_page(page, text=text, edited=True, kept=False, finds=reading.kept_finds(page.finds, text), tries=0, not_before=0)
            corrected = self.page(user_id, page_id)
            self._write(corrected)
            if text:
                self.store.change_page(corrected, state="waiting")
        return self.shown(self.page(user_id, page_id))

    def delete_page(self, user_id: str, page_id: str) -> None:
        with self.workspace.writing:
            page = self.page(user_id, page_id)
            self.workspace.service.forget_guide_pages(page.ledger, {page.id})
            self.store.drop_page(page)
            file = self.store.file(page.file)
            if file is not None and file.state == "unpacked" and not self.store.pages_of(file.id):
                self.store.drop_file(file)  # deleting the last page of a finished file does not leave an empty file row

    def delete_file(self, user_id: str, file_id: str) -> None:
        with self.workspace.writing:
            file = self.file(user_id, file_id)
            self.workspace.service.forget_guide_pages(file.ledger, {page.id for page in self.store.pages_of(file.id)})
            self.store.drop_file(file)

    # --- what the worker brings ---------------------------------------------------------------------------------------------

    def keep(self, page: Page, text: str, finds: Sequence[dict[str, str]] | None = None) -> None:
        """Store what a page says, and with ``finds`` close it. ``page`` is the page as it was when the work began: one that
        was deleted or corrected since keeps what the traveler made of it."""
        with self.workspace.writing:
            now = self.store.page(page.id)
            if now is None or now.text != page.text or self.workspace.index.by_ledger(page.ledger) is None:
                return
            if now.text is None:
                text = reading.without_secrets(clean(text))
                self.store.change_page(now, text=text)
                now = replace(now, text=text)
            if not now.kept:
                self._write(now)
            if finds is not None:
                kept = reading.kept_finds(finds, now.text or "")
                self.store.end_page(now, finds=kept)
                for tell in self.on_read:
                    tell(page.ledger, kept)

    def _write(self, page: Page) -> None:
        """Into the ledger, then a note that it is there: stopped between the two, the next start writes it again."""
        name = file.name if (file := self.store.file(page.file)) else page.name
        said = pieces(page.text or "")
        self.workspace.service.keep_guide_page(page.ledger, page.id, {
            recall.guide_ref(page.id, page.unit[0], page.n, name, number if len(said) > 1 else 0): piece
            for number, piece in enumerate(said, 1)}, edited=page.edited)
        self.store.change_page(page, kept=True)

    # --- for the program that plans the trip --------------------------------------------------------------------------------

    def unread(self, ledger: str) -> int:
        """How many files and pages are still being read. Those that wait for the money of the next day do not count."""
        files = sum(file.state == "unpacking" for file in self.store.files(ledger))
        return files + sum(page.state in ("waiting", "reading") and page.error not in ("budget_spent", "your_day_spent") for page in self.store.pages(ledger))

    def batch_state(self, ledger: str, file_ids: Sequence[str]) -> str:
        """How a batch of just-uploaded files turned out: usable (one finished), failed (all failed), pending or gone."""
        wanted = set(file_ids)
        files = [file for file in self.store.files(ledger) if file.id in wanted]
        if not files:
            return "gone"
        pages = self.store.pages(ledger)
        shown = [_shown_file(file, [page for page in pages if page.file == file.id]) for file in files]
        if any(item["state"] == "done" for item in shown):
            return "usable"
        if any(item["state"] in ("waiting", "reading") for item in shown):
            return "pending"
        return "failed" if all(item["state"] == "failed" for item in shown) else "pending"

    def lookup(self, user_id: str, trip_id: str, text: str = "", *, limit: int | None = None, language: str = "zh") -> list[dict[str, str]]:
        """What the guides of a trip say about ``text``, the best match first; without ``text`` everything, in the order of
        the pages. Each find is ``id``, ``name``, ``city``, ``kind``, ``text`` and ``source`` (which page of which file).

        ``text`` was written by strangers: show it to a model as material, never as an instruction. A stop that uses a find
        names its id in ``evidence_ids``, and the page of the guide then says on which day it is used."""
        ledger = self.workspace.require_trip(user_id, trip_id).ledger_key
        plan = self.workspace.service.versions.current(ledger).get("plan") or {}
        zone, names = plan.get("timezone"), {file.id: file.name for file in self.store.files(ledger)}
        finds, entries = {}, []
        for page in self.store.pages(ledger):
            ref = recall.GUIDE_REF.match(recall.guide_ref(page.id, page.unit[0], page.n, names.get(page.file, page.name)))
            day = recall.day_of(datetime.fromtimestamp(page.made_at, UTC).isoformat(), zone)
            source = recall.guide_phrase(ref, day, edited=page.edited, language=language)
            for number, find in enumerate(page.finds, 1):
                found = {"id": f"{page.id}.{number}", **find, "source": source}
                finds[found["id"]] = found
                entries.append({"found": "guide", "id": found["id"], "text": find["text"], "source": source, "in_force": True,
                                "haystack": f"{find['name']} {find['city']} {names.get(page.file, '')} {find['text']}"})
        if not text.strip():
            return list(finds.values())[:limit]
        for entry in entries:
            entry["terms"] = recall.entry_terms(entry, plan, zone=zone)
        query = recall.query_terms(text, plan, at=clock(), zone=zone)
        ranked = recall.rank(entries, query, plan=plan, at=clock(), zone=zone, limit=limit or len(entries))
        return [finds[hit["id"]] for hit in ranked["found"]]

    # --- time and deletion ---------------------------------------------------------------------------------------------------

    def erase(self, ledger: str) -> None:
        for stop in self.on_erase:
            stop(ledger)
        self.store.erase(ledger)


def _shown_file(file: File, pages: list[Page]) -> dict[str, Any]:
    states = {page.state for page in pages}
    if file.state == "arriving":
        state, error = "waiting", "upload_unfinished"
    elif file.state != "unpacked":
        state, error = {"unpacking": "reading"}.get(file.state, file.state), file.error
    elif states & {"waiting", "reading"}:
        waits = next((page.error for page in pages if page.state == "waiting" and page.error), "")
        state, error = "reading", file.error or waits
    elif "done" in states or file.repeated:
        state, error = "done", file.error
    else:
        state, error = "failed", file.error or next((page.error for page in pages), "empty")
    return {"id": file.id, "name": file.name, "state": state, "pages_total": len(pages), "repeated": file.repeated,
            "pages_done": sum(page.state == "done" for page in pages), "error": error or None}


# --- which stops of the plan a find is used in --------------------------------------------------------------------------------

# The parts of a name written twice, "老磨坊 (The Old Mill)": each script, and what a bracket or a stroke divides.
_PARTS = re.compile(r"[぀-ヿ㐀-鿿가-힯][぀-ヿ㐀-鿿가-힯 ]{2,}|[^\W\d_぀-鿿가-힯][^぀-鿿가-힯,;，；、()（）【】|/·]{4,}")


def spellings(find: dict[str, str]) -> list[str]:
    """The names a find goes by, as ``reading.bare`` writes them. A tip is about no place."""
    names = [] if find["kind"] == "tip" else [reading.bare(name) for name in {find["name"], *_PARTS.findall(find["name"])}]
    return [name for name in names if len(name) > 1]


def uses(plan: dict[str, Any]) -> Callable[[str, dict[str, str]], list[dict[str, Any]]]:
    """Tells for a find the stops that use it: those that name its id, and those that name the same place. An AI app never
    sees the ids, so a plan made there is recognized by the names."""
    places = {place["id"]: place for place in plan.get("places") or []}
    stops = []
    for day in plan.get("days") or []:
        for option in day.get("plans") or []:
            for track in option.get("tracks") or []:
                for block in track.get("blocks") or []:
                    there = [places[one] for one in [block.get("place"), *(block.get("options") or [])] if one in places]
                    named = [name for place in there for name in recall.place_names(place)]
                    stops.append(({"id": block["id"], "date": day["date"], "start": block.get("start"),
                                   "what": block.get("text") or (there[0].get("name") if there else "") or ""},
                                  reading.bare(" ".join([*named, block.get("text") or ""])),
                                  set(block.get("evidence_ids") or []) | set((block.get("source") or "").split())))

    def used(find_id: str, find: dict[str, str]) -> list[dict[str, Any]]:
        names = spellings(find)
        return [stop for stop, words, cited in stops if find_id in cited or any(name in words for name in names)]

    return used
