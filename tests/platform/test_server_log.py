"""The hosted site's log names the kind and place of a failure. /privacy says so; what a traveler wrote stays out."""
from __future__ import annotations

import asyncio
import io
import logging
import sys
import threading
import warnings
from contextlib import asynccontextmanager

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from uvicorn.lifespan.on import LifespanOn

from tripwright.platform import cloud_server
from tripwright.platform.server_log import write_kinds_and_places_only

WORDS = "Surprise party for Omar"


@pytest.fixture
def log(monkeypatch):
    """What has been written since the last look."""
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    for name in ("uvicorn", "uvicorn.error"):  # servers that other tests started set up their own output
        monkeypatch.setattr(logging.getLogger(name), "handlers", [])
        monkeypatch.setattr(logging.getLogger(name), "propagate", True)
    monkeypatch.setattr(logging, "raiseExceptions", True)
    for hook in ("excepthook", "unraisablehook"):
        monkeypatch.setattr(sys, hook, getattr(sys, hook))
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    levels = {logger: logger.level for logger in (root, *map(logging.getLogger, ("uvicorn", "uvicorn.error", "httpx")))}
    logging.getLogger("uvicorn.error").setLevel(logging.NOTSET)
    write_kinds_and_places_only()
    seen = io.StringIO()
    root.handlers[0].setStream(seen)

    def look():
        said = seen.getvalue()
        seen.seek(0)
        seen.truncate()
        return said

    yield look
    logging.captureWarnings(False)
    for logger, level in levels.items():
        logger.setLevel(level)


def test_a_lookup_leaves_no_address(log):
    logging.getLogger("httpx").setLevel(logging.NOTSET)
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200))) as client:
        client.get("https://places.example/search", params={"q": WORDS})
    assert log() == ""
    logging.getLogger("httpx").warning("slow answer from https://places.example/search?q=%s", WORDS)
    written = log()
    assert "WARNING httpx: test_server_log.py:" in written and "Surprise" not in written


def test_an_unexpected_error_leaves_its_kind_and_place(log):
    def draw():
        try:
            raise KeyError(WORDS)
        except KeyError as error:
            raise ValueError(f"cannot draw: {WORDS}") from error

    for name in ("uvicorn.error", "mcp.server.mcpserver.server"):
        try:
            draw()
        except ValueError:
            logging.getLogger(name).exception("Exception in ASGI application" if name.startswith("uvicorn") else f"Tool failed: {WORDS}")
        written = log()
        assert "ValueError > test_server_log.py:" in written and "KeyError > test_server_log.py:" in written
        assert "Surprise" not in written and "Omar" not in written and written.count("\n") == 1


def test_parts_shared_with_a_personal_server_are_not_quoted_either(log, monkeypatch):
    from tripwright.adapters.mcp import unexpected
    from tripwright.jobs import Jobs

    try:
        raise LookupError(WORDS)
    except LookupError as error:
        unexpected("turn", error)
    assert "ERROR tripwright.tools: mcp.py:" in (written := log()) and "LookupError > test_server_log.py:" in written
    assert "Surprise" not in written

    jobs = Jobs(store=None)

    def step():
        jobs.stopping.set()
        raise RuntimeError(WORDS)

    monkeypatch.setattr(jobs, "background_step", step)
    jobs.start()
    jobs.thread.join(10)
    assert "jobs.py:" in (written := log()) and "RuntimeError > jobs.py:" in written and "Surprise" not in written


def test_what_nobody_caught_and_what_failed_together_is_written_by_kind(log):
    def lost():
        raise ExceptionGroup(WORDS, [ValueError(WORDS), OSError(WORDS)])

    thread = threading.Thread(target=lost)
    thread.start()
    thread.join(10)
    warnings.warn(WORDS, stacklevel=1)
    written = log()
    assert all(kind in written for kind in ("ExceptionGroup > ", "ValueError", "OSError", "WARNING py.warnings"))
    assert "Surprise" not in written


@pytest.mark.parametrize("when", ["startup", "shutdown"])
def test_a_server_that_cannot_start_or_stop_says_which_error_and_where(log, when):
    @asynccontextmanager
    async def lifespan(_app):
        if when == "startup":
            raise ValueError(WORDS)
        yield
        raise ValueError(WORDS)

    async def run():
        life = LifespanOn(uvicorn.Config(Starlette(lifespan=lifespan), log_config=None))
        await life.startup()
        await life.shutdown()

    asyncio.run(run())
    written = log()
    assert "ERROR uvicorn.error: on.py:" in written and "ValueError > " in written and "test_server_log.py:" in written
    assert f"Application {when} failed" in written and "Surprise" not in written


def test_a_visitor_cannot_put_an_address_in_the_log(log):
    logging.getLogger("uvicorn.error").info('%s - "WebSocket %s" 403', "192.0.2.7:1", f"/trips/{WORDS}")
    assert "INFO uvicorn.error: test_server_log.py:" in (written := log()) and "Surprise" not in written and "192.0.2.7" not in written


def test_the_server_starts_with_this_log(monkeypatch):
    order = []
    monkeypatch.setattr(cloud_server, "build_staging_app_from_env", lambda: order.append("built") or "app")
    monkeypatch.setattr(cloud_server, "write_kinds_and_places_only", lambda: order.append("log"))
    monkeypatch.setattr(cloud_server.uvicorn, "run", lambda app, **kept: order.append((app, kept["log_config"], kept["access_log"])))
    cloud_server.main()
    assert order == ["built", "log", ("app", None, False)]
