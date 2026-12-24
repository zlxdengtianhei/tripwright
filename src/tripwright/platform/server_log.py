"""What the hosted site writes to its log: the kind and place of a failure, never what a traveler wrote.

Libraries put request addresses, arguments and exception messages in their records. A trip's name, a place that was
looked up or a sentence can be in any of them, so none of that text is written.
"""
from __future__ import annotations

import logging
import traceback
from pathlib import Path

_OWN = ("tripwright", "uvicorn")  # their messages are written here or by the server, and quote nobody


def kind_and_place(error: BaseException) -> str:
    frames = traceback.extract_tb(error.__traceback__)[-3:]
    return f"{type(error).__name__} at " + " > ".join(f"{Path(frame.filename).name}:{frame.lineno}" for frame in frames)


class KindAndPlace(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        own = record.name.split(".", 1)[0] in _OWN
        said = record.getMessage() if own else f"{Path(record.pathname).name}:{record.lineno}"
        line = f"{self.formatTime(record)} {record.levelname} {record.name}: {said.strip()}"
        error = record.exc_info[1] if record.exc_info else None
        while error is not None:
            line += f"; {kind_and_place(error)}"
            error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
        return line


def write_kinds_and_places_only() -> None:
    """Call after the app is built: libraries set up the root logger while they load."""
    handler = logging.StreamHandler()
    handler.setFormatter(KindAndPlace())
    logging.basicConfig(level=logging.WARNING, handlers=[handler], force=True)
    logging.getLogger("uvicorn").setLevel(logging.INFO)  # started, stopped
    logging.raiseExceptions = False  # a record that cannot be written would otherwise be printed with its message
