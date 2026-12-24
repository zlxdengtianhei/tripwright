"""Text from anywhere, made fit to be stored, shown and found."""
from __future__ import annotations

import re

PIECE = 3500  # characters in one piece of text: `query(kind="saved")` returns an entry whole up to 4,000


def clean(words: str) -> str:
    """Characters that can be stored and shown, with no run of blanks or of empty lines."""
    words = re.sub(r"[^\S\n]+", " ", words.replace("\r\n", "\n").replace("\r", "\n"))
    words = "".join(char for char in words if (char == "\n" or ord(char) >= 32) and not 0xD800 <= ord(char) < 0xE000)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r" ?\n ?", "\n", words)).strip()


def pieces(words: str, limit: int = PIECE) -> list[str]:
    """Cut where the writer paused: at an empty line, else at the end of a line or sentence, else at the limit."""
    out = []
    while len(words) > limit:
        at = max(words.rfind("\n\n", limit // 2, limit), 0) or max(words.rfind("\n", limit // 2, limit), 0) \
            or max((words.rfind(end, limit // 2, limit) + 1 for end in "。！？.!? "), default=0) or limit
        out.append(words[:at].rstrip())
        words = words[at:].lstrip()
    return [piece for piece in [*out, words] if piece]
