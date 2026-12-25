"""The waiting work of the guides: unpack what has arrived, read the pages, and go on after a restart.

What is to be done is in the store and nowhere else, so stopping the server at any point loses at most the page being read.
One file is unpacked at a time, in a process with little memory; a few pages are read at a time. When the model is busy or
the site's money for the day is spent, the pages wait. That is not a failure, and the traveler is told that it is still going on.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool

from tripwright.platform.guides import reading
from tripwright.platform.guides.library import SIGN_IN_FIRST, Guides
from tripwright.platform.guides.store import FILE_TRIES, File, Full, Gone, Page
from tripwright.platform.guides.words import clean
from tripwright.platform.model_router import AnswerLost, BudgetExceededError, ModelRouter, ProviderError
from tripwright.providers.pages import FetchedPage, PageReader, PageUnavailable

log = logging.getLogger("tripwright.guides")
UNPACK = [sys.executable, "-I", "-m", "tripwright.platform.guides.unpack"]
AT_ONCE = 4  # pages being read
LOOK_EVERY_S = 1.0
SILENT_S = 240  # a page that takes the unpacking process longer than this is given up
PAGE_TRIES = 4
PATIENCE_S = 120.0
PAUSE_S, LONGEST_PAUSE_S = 10.0, 300.0
NO_MONEY_S = 900.0
SHORTEST_PAGE = 200  # characters: a web page with less than this did not show its text to us


@dataclass
class _Running:
    file: File
    process: asyncio.subprocess.Process


class GuideWorker:
    def __init__(self, guides: Guides, models: ModelRouter) -> None:
        self.guides, self.store, self.models = guides, guides.store, models
        self._unpacking: _Running | None = None
        self._pause_until, self._pauses = 0.0, 0
        self._no_money = False
        guides.on_erase.append(self._stop_unpacking)

    async def run(self, stopping: asyncio.Event) -> None:
        pages: dict[str, asyncio.Task[None]] = {}
        unpacking: asyncio.Task[None] | None = None
        try:
            while not stopping.is_set():
                pages = {page: task for page, task in pages.items() if not task.done()}
                try:
                    if (unpacking is None or unpacking.done()) and (file := await run_in_threadpool(self.store.next_file)):
                        unpacking = asyncio.create_task(self._guarded(self._unpack(file)))
                    if len(pages) < AT_ONCE and time.monotonic() >= self._pause_until:
                        for page in await run_in_threadpool(self.store.next_pages, set(pages), AT_ONCE - len(pages)):
                            pages[page.id] = asyncio.create_task(self._guarded(self._read(page)))
                except Exception as error:
                    log.error("guides: cannot see what is to be done: %s", type(error).__name__)
                try:
                    await asyncio.wait_for(stopping.wait(), LOOK_EVERY_S)
                except TimeoutError:
                    continue
        finally:
            running = [task for task in [unpacking, *pages.values()] if task is not None and not task.done()]
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)

    async def _guarded(self, work) -> None:
        """One page or file that fails in a way nobody thought of does not stop the others."""
        try:
            await work
        except Exception as error:
            log.error("guides: %s", type(error).__name__, exc_info=True)
            await asyncio.sleep(5)

    # --- unpacking ----------------------------------------------------------------------------------------------------------

    async def _unpack(self, file: File) -> None:
        tries = file.tries + 1
        if not await run_in_threadpool(self.store.change_file, file, tries=tries):
            return
        if tries > FILE_TRIES:  # it broke the process, or the server, every time
            return await run_in_threadpool(self.store.end_file, file, "unreadable")
        if file.link and not self.store.original(file).stat().st_size:
            if error := await self._fetch(file):
                return await run_in_threadpool(self.store.end_file, file, error)
        try:
            await self._pages_of(file)
        except Full as full:
            await run_in_threadpool(self.store.end_file, file, full.code)
        except Gone:
            pass

    async def _fetch(self, file: File) -> str:
        """Why the page behind a link cannot be read, or nothing when its text is here."""

        async def fetch() -> FetchedPage:
            reader = PageReader()
            try:
                return await reader.fetch(file.link)
            finally:
                await reader.aclose()

        try:
            page = await run_in_threadpool(lambda: asyncio.run(fetch()))
        except PageUnavailable as unavailable:
            return "link_needs_sign_in" if any(f"HTTP {code}" in unavailable.reason for code in (401, 403, 429, 451)) else "link_unreachable"
        words = clean(page.text)
        if page.js_only or len(words) < SHORTEST_PAGE or SIGN_IN_FIRST.search(urlsplit(page.final_url).netloc):
            return "link_needs_sign_in"
        await run_in_threadpool(self.store.original(file).write_text, words, "utf-8")
        return ""

    async def _pages_of(self, file: File) -> None:
        process = await asyncio.create_subprocess_exec(
            *UNPACK, str(self.store.original(file)), str(self.store.folder(file)), "--name", file.name,
            "--after", str(file.unpacked), "--unpacked", str(self.guides.limits.unpacked), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            env={"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8"}, limit=1024 * 1024)
        self._unpacking, begun = _Running(file, process), None
        account = await run_in_threadpool(self.guides.account, file.ledger)
        try:
            while True:
                try:
                    line = await asyncio.wait_for(process.stdout.readline(), SILENT_S)
                except TimeoutError:
                    line = b""
                told = json.loads(line) if line.endswith(b"\n") else None
                if told is None:  # it broke on the page it had begun, if it got that far; the next start goes on behind it
                    if begun is not None:
                        await run_in_threadpool(self._add, file, account, {**begun, "error": "unreadable"})
                    log.warning("guides: the unpacking process ended early")
                    return
                if why := told.pop("why", None):
                    log.info("guides: a page could not be read: %s", why)
                if told.pop("end", False):
                    return await run_in_threadpool(self.store.end_file, file, told.get("error", ""))
                if told.pop("begun", None):
                    begun = told
                    continue
                begun = None
                await run_in_threadpool(self._add, file, account, told)
        finally:
            self._unpacking = None
            if process.returncode is None:
                process.kill()
            await process.communicate()  # also reads what is left in the pipe, so that it is closed

    def _add(self, file: File, account: list[str], told: dict) -> None:
        if "text" in told:
            told["text"] = reading.without_secrets(told["text"])
        page = self.store.add_page(file, self.guides.limits, account, **told)
        if page is not None and page.text is not None:
            self.guides.keep(page, page.text)

    def _stop_unpacking(self, ledger: str) -> None:
        """The trip is being deleted: nothing may write into its folder any more."""
        running = self._unpacking
        if running is not None and running.file.ledger == ledger and running.process.returncode is None:
            try:
                os.kill(running.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    # --- reading ------------------------------------------------------------------------------------------------------------

    async def _read(self, page: Page) -> None:
        if not await run_in_threadpool(self.store.change_page, page, state="reading", error=""):
            return
        try:
            if page.text is not None:
                await run_in_threadpool(self.guides.keep, page, page.text)
                finds = reading.text_answer(await self._ask(page, reading.TEXT_SYSTEM, reading.text_message(page.text), reading.TEXT_ANSWER))
                return await run_in_threadpool(self.guides.keep, page, page.text, finds)
            texts, finds = [], []
            for path in self.store.slices(page):  # one at a time: shown together, the model mixes up lines that look alike
                answered = self.store.answer(path)  # a long page that had to wait goes on behind its last answer
                if not answered.is_file():
                    message = reading.picture_message(await run_in_threadpool(path.read_bytes), next(filter(None, texts), ""))
                    answer = await self._ask(page, reading.PICTURE_SYSTEM, message, reading.PICTURE_ANSWER)
                    reading.picture_answer(answer)
                    await run_in_threadpool(answered.write_text, answer, "utf-8")
                text, found = reading.picture_answer(await run_in_threadpool(answered.read_text, "utf-8"))
                texts, finds = [*texts, text], finds + found
            if (text := reading.joined(texts)) is None:
                await run_in_threadpool(self.store.change_page, page, state="failed", error="blurred")
            else:
                await run_in_threadpool(self.guides.keep, page, text, finds)
        except FileNotFoundError:  # its trip or file was deleted, or the day was over
            await run_in_threadpool(self.store.change_page, page, state="failed", error="picture_gone", slices=0)
        except BudgetExceededError as error:
            if error.kind in ("account_daily_cost", "user_daily_cost"):
                await run_in_threadpool(self.store.change_page, page, state="waiting", error="your_day_spent",
                                        not_before=time.time() + NO_MONEY_S)
                return
            if not self._no_money:
                log.warning("guides: the money of the day is spent; pages wait")
            self._no_money = True
            self._pause_until = time.monotonic() + NO_MONEY_S
            await run_in_threadpool(self.store.change_page, page, state="waiting", error="budget_spent")
        except ProviderError as error:
            never_sent = error.status_code is None and error.retryable and not isinstance(error, AnswerLost)
            if never_sent or error.status_code in (401, 403, 404, 429, 503):
                self._pause(error.status_code)  # the model is busy or cannot be reached: no fault of this page
            else:
                await self._not_read(page, "model_unavailable" if error.retryable else "not_readable_for_model")
        except reading.Unusable:
            await self._not_read(page, "not_readable_for_model")
        except Exception as error:  # counted like the others: each time costs money
            log.error("guides: %s", type(error).__name__, exc_info=True)
            await self._not_read(page, "model_unavailable")

    async def _ask(self, page: Page, system: str, message: dict, shape: dict) -> str:
        record = self.guides.workspace.index.by_ledger(page.ledger)
        if record is None:
            raise FileNotFoundError
        response = await self.models.complete(
            "multimodal", [message], system_prefix=system, output_schema=shape, effort="low", user_id=record.user_id,
            max_output_tokens=reading.MAX_OUTPUT_TOKENS, timeout_s=PATIENCE_S, own_pace=True)
        self._no_money, self._pauses = False, 0
        if response.stop_reason not in ("end_turn", None):
            raise reading.Unusable(response.stop_reason)
        return response.text

    def _pause(self, status: int | None) -> None:
        """For all pages, longer each time, until one is read again."""
        if time.monotonic() >= self._pause_until:
            pause = min(LONGEST_PAUSE_S, PAUSE_S * 2 ** self._pauses)
            self._pauses += 1
            self._pause_until = time.monotonic() + pause
            (log.error if status in (401, 403, 404) else log.info)("guides: the model does not answer (%s); next try in %d s", status, pause)

    async def _not_read(self, page: Page, error: str) -> None:
        tries = page.tries + 1
        log.warning("guides: a page was not read, %d of %d: %s", tries, PAGE_TRIES, error)
        if tries >= PAGE_TRIES:
            await run_in_threadpool(self.store.change_page, page, state="failed", error=error, tries=tries)
        else:
            await run_in_threadpool(self.store.change_page, page, tries=tries, not_before=time.time() + PAUSE_S * 3 ** (tries - 1))
