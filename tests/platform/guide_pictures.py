"""Pictures with words in them that a program can draw and a program can read, and the files people put them in.

A line of text is a band of one color, 60 rows high. ``Colors`` knows which words belong to a color, so what was cut,
shrunk and turned on the way can be read from the picture itself.
"""
from __future__ import annotations

import io
import zipfile
from collections.abc import Sequence

import pypdfium2
from PIL import Image

BAND, WIDTH = 60, 400


class Colors:
    """One color for each line of words, far enough apart to survive a JPEG."""

    def __init__(self) -> None:
        self.words: list[str] = [""]  # white says nothing

    def of(self, line: str) -> tuple[int, int, int]:
        if line not in self.words:
            self.words.append(line)
        number = self.words.index(line)
        return (255, 255, 255) if number == 0 else (number % 6 * 40, number // 6 % 6 * 40, number // 36 % 6 * 40)

    def read(self, color: tuple[int, int, int]) -> str:
        nearest = min(range(len(self.words)), key=lambda number: sum(abs(a - b) for a, b in zip(self.of(self.words[number]), color)))
        return self.words[nearest]


def drawn(colors: Colors, text: str, *, kind: str = "PNG", width: int = WIDTH, **options) -> bytes:
    lines = text.split("\n")
    image = Image.new("RGB", (width, BAND * len(lines)), "white")
    for number, line in enumerate(lines):
        image.paste(colors.of(line), (0, BAND * number, width, BAND * (number + 1)))
    out = io.BytesIO()
    image.save(out, kind, **({"lossless": True} if kind == "WEBP" else {}), **options)
    return out.getvalue()


def zipped(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return out.getvalue()


def bound(pictures: list[bytes]) -> bytes:
    """A PDF with one picture on each page."""
    images = [Image.open(io.BytesIO(one)).convert("RGB") for one in pictures]
    out = io.BytesIO()
    images[0].save(out, "PDF", save_all=True, append_images=images[1:])
    pypdfium2.PdfDocument(out.getvalue()).close()  # it is one
    return out.getvalue()


def word(text: str, pictures: Sequence[bytes] = ()) -> bytes:
    """A Word document as far as anybody reads it."""
    space = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in text.split("\n"))
    return zipped({"[Content_Types].xml": b"<Types/>",
                   "word/document.xml": f'<w:document xmlns:w="{space}"><w:body>{body}</w:body></w:document>'.encode(),
                   **{f"word/media/image{number}.png": one for number, one in enumerate(pictures, 1)}})
