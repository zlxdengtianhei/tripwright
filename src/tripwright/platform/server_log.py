"""What the hosted site writes to its log: the kind and place of a failure, never what a traveler wrote.

Libraries, and the parts shared with a personal server whose owner reads the log, put request addresses, arguments and
exception messages in their records. A trip's name, a place that was looked up or a sentence can be in any of them. So
a record is written without its message, unless it comes from a logger named here.
"""
from __future__ import annotations

import logging
import sys
import threading
import traceback
from pathlib import Path

# Every message of these was read: they hold kinds, counts and version numbers. Read a new message before it goes in.
_QUOTE_NOBODY = {"tripwright.erasure", "tripwright.guides", "tripwright.mail", "tripwright.place_time", "tripwright.planner",
                 "tripwright.platform.wechat", "tripwright.trip_changes", "tripwright.trip_workspace"}
# Of the web server only these. Another message of it can hold a request address or, when starting fails, a whole traceback.
_STARTED_AND_STOPPED = ("Started server process", "Application startup", "Application shutdown", "Finished server process")


def kinds_and_places(error: BaseException | None) -> list[str]:
    """The error, those it came from, and those inside a group."""
    said: list[str] = []
    while error is not None:
        frames = traceback.extract_tb(error.__traceback__)[-3:]
        said.append(" > ".join([type(error).__name__] + [f"{Path(frame.filename).name}:{frame.lineno}" for frame in frames]))
        for inner in getattr(error, "exceptions", ()):
            said += kinds_and_places(inner)
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return said


class KindAndPlace(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        place = f"{Path(record.pathname).name}:{record.lineno}"
        line = f"{self.formatTime(record)} {record.levelname} {record.name}: "
        read = record.name in _QUOTE_NOBODY or record.name == "uvicorn.error" and str(record.msg).startswith(_STARTED_AND_STOPPED)
        line += record.getMessage().strip() if read else place
        errors = [record.exc_info[1]] if record.exc_info else []
        errors += [part for part in record.args or () if isinstance(part, BaseException)]
        errors = errors or [sys.exc_info()[1]]  # the one being handled, if the record does not name it
        return "; ".join([line, *(said for error in errors for said in kinds_and_places(error))])


def write_kinds_and_places_only() -> None:
    """Call after the app is built: libraries set up the root logger while they load."""
    handler = logging.StreamHandler()
    handler.setFormatter(KindAndPlace())
    logging.basicConfig(level=logging.WARNING, handlers=[handler], force=True)
    logging.getLogger("uvicorn").setLevel(logging.INFO)  # started, stopped
    logging.raiseExceptions = False  # a record that cannot be written would otherwise be printed with its message
    # Python prints these itself, message included, unless they are taken over.
    logging.captureWarnings(True)
    stray = logging.getLogger("tripwright.stray")
    sys.excepthook = lambda *error: stray.critical("the server stopped", exc_info=error)
    sys.unraisablehook = threading.excepthook = lambda lost: stray.error(
        "nobody caught this", exc_info=(lost.exc_type, lost.exc_value, lost.exc_traceback))
