"""Turn one uploaded file into pages: pictures small enough for the model and for the reader, or pieces of text.

Runs as a process of its own (``python -I -m tripwright.platform.guides.unpack``). The file comes from a stranger and the
decoders are written in C, so this process has no secrets in its environment and limits on memory and time: a file that
breaks a decoder ends this process and not the site. It prints a JSON line before and after each page. Whoever reads them
can start it again behind the page that broke it; that is also how work goes on after a restart.

The kind of a file is read from its content; its name is only shown.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import resource
import sys
import zipfile
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path, PurePosixPath
from typing import IO, Any, NamedTuple
from xml.etree import ElementTree

from PIL import Image, ImageOps

from tripwright.platform.guides.words import clean, pieces

MAX_PIXELS = 50_000_000  # a 48-megapixel photo of a phone; decoded it takes 200 MB
READ_SIDE = 1600  # the shorter side of a picture as the model reads it
KEPT_WIDTH, KEPT_HEIGHT = 1200, 60_000  # the picture the traveler checks against; a JPEG has at most 65,535 rows
TALL = 3  # taller than this many times its width: cut into slices of twice the width, each with a quarter of it repeated
MOST_SLICES = 40  # a screenshot of 90,000 rows; a longer one is not a page anybody reads
MAX_TEXT = 4_000_000  # bytes of a text file, or characters of a document; more than a trip takes anyway
MEMORY, SECONDS = 640 * 1024 * 1024, 1800  # the container has 1 GB, and the site needs its part of that
CHUNK = 1024 * 1024
PICTURES = ("PNG", "JPEG", "GIF", "WEBP", "HEIF")
LEFTOVERS = re.compile(r"\.|Thumbs\.db$|desktop\.ini$", re.I)  # what a computer adds to a folder


class Refused(Exception):
    """This page cannot be read. The others can."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Stop(Refused):
    """Nothing more of this file is read."""


class Page(NamedTuple):
    name: str
    unit: str  # image, page or text
    make: Callable[[Path], dict[str, Any]]  # writes beside the path it gets, and says what it made


class Room:
    """Bytes this file may still unpack to, counted as they come out: what an archive says about its sizes may be a lie."""

    def __init__(self, left: int) -> None:
        self.left = left

    def copy(self, source: IO[bytes], target: IO[bytes]) -> None:
        while chunk := source.read(CHUNK):
            self.left -= len(chunk)
            if self.left < 0:
                raise Stop("unpacks_too_large")
            target.write(chunk)


# --- what is in the file ---------------------------------------------------------------------------------------------


def kind_of(head: bytes) -> str | None:
    if head.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")) or head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"heim", b"heis", b"hevc", b"mif1", b"msf1"):
        return "image"
    if b"%PDF-" in head:
        return "pdf"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return "zip"
    if head.startswith((b"\xff\xfe", b"\xfe\xff")) or head and b"\0" not in head:
        return "text"
    return None


def pages_of(path: Path, name: str, room: Room, *, depth: int = 0) -> Iterator[Page]:
    with path.open("rb") as file:
        kind = kind_of(file.read(1024))
    if kind == "image":
        yield Page(name, "image", partial(picture, path))
    elif kind == "pdf":
        yield from pdf(path, name)
    elif kind == "zip":
        with zipfile.ZipFile(path) as archive:
            if "word/document.xml" in archive.NameToInfo:
                yield from docx(archive, path, name, room)
            elif "[Content_Types].xml" in archive.NameToInfo or depth > 1:  # a spreadsheet, slides, an archive in one in one
                raise Refused("unsupported")
            else:
                yield from members(archive, path, room, depth)
    elif kind == "text":
        yield from text(path, name)
    else:
        raise Refused("unsupported" if path.stat().st_size else "empty")


def natural(name: str) -> list[tuple[int, int, str]]:
    """IMG_2 before IMG_10: the order the pictures were taken in."""
    return [(0, int(part), "") if part.isdigit() else (1, 0, part.lower()) for part in re.split(r"(\d{1,18})", name) if part]


def shown_name(member: zipfile.ZipInfo) -> str:
    """A name without the UTF-8 mark is read as the computer that wrote it meant it: UTF-8 on a Mac, GB 18030 on a Chinese Windows."""
    name = member.filename
    if not member.flag_bits & 0x800:
        raw = name.encode("cp437", "replace")
        for encoding in ("utf-8", "gb18030"):
            try:
                name = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
    return PurePosixPath(name.replace("\\", "/")).name[-200:] or "?"


def members(archive: zipfile.ZipFile, path: Path, room: Room, depth: int) -> Iterator[Page]:
    """The files of an archive in the order of their names. They are written under a name made here, never under theirs."""
    inside = sorted((member for member in archive.infolist() if not member.is_dir() and "__MACOSX/" not in member.filename
                     and not LEFTOVERS.match(shown_name(member))), key=lambda member: natural(member.filename))
    if not inside:
        raise Refused("empty")
    if all(member.flag_bits & 0x1 for member in inside):
        raise Refused("encrypted")
    for number, member in enumerate(inside):
        name, copy = shown_name(member), path.with_name(f"{path.name}.{number}")
        try:
            if member.flag_bits & 0x1:
                raise Refused("encrypted")
            with archive.open(member) as file:
                kind = kind_of(file.read(1024))
            if kind == "image":  # counted without unpacking it, so going on behind a page is quick
                yield Page(name, "image", partial(unpacked_picture, archive, member, copy, room))
                continue
            with archive.open(member) as file, copy.open("wb") as target:
                room.copy(file, target)
            yield from pages_of(copy, name, room, depth=depth + 1)
        except Stop:
            raise
        except Exception as error:
            yield Page(name, "image", partial(refuse, code_of(error)))
        finally:
            copy.unlink(missing_ok=True)


def refuse(code: str, _beside: Path) -> dict[str, Any]:
    raise Refused(code)


def code_of(error: Exception) -> str:
    return error.code if isinstance(error, Refused) else "unreadable"


# --- pictures --------------------------------------------------------------------------------------------------------


def unpacked_picture(archive: zipfile.ZipFile, member: zipfile.ZipInfo, copy: Path, room: Room, beside: Path) -> dict[str, Any]:
    with archive.open(member) as file, copy.open("wb") as target:
        room.copy(file, target)
    return picture(copy, beside)


def picture(path: Path, beside: Path) -> dict[str, Any]:
    import pi_heif

    pi_heif.register_heif_opener()
    Image.MAX_IMAGE_PIXELS = None  # the limit is ours, and has a code of its own
    with Image.open(path, formats=PICTURES) as image:  # an animation stands on its first frame
        if image.width * image.height > MAX_PIXELS or image.height > MOST_SLICES * 2 * image.width:
            raise Refused("image_too_large")
        image.draft("RGB", (READ_SIDE, READ_SIDE))  # a large JPEG is decoded at a half or a quarter
        if image.mode not in ("RGB", "RGBA"):
            image = image.convert("RGBA" if image.has_transparency_data else "RGB")
        image = smaller(image, READ_SIDE / min(image.size))
        ImageOps.exif_transpose(image, in_place=True)
        if image.mode == "RGBA":
            white = Image.new("RGB", image.size, "white")
            white.paste(image, mask=image.getchannel("A"))
            image = white
        return saved(image, beside)


def smaller(image: Image.Image, share: float) -> Image.Image:
    if share >= 1:
        return image
    return image.resize((max(1, round(image.width * share)), max(1, round(image.height * share))), Image.Resampling.LANCZOS)


def slices(width: int, height: int) -> list[tuple[int, int]]:
    """From which row to which each slice goes. A page that is not tall is one slice."""
    if height <= TALL * width:
        return [(0, height)]
    step, repeated = 2 * width - width // 4, width // 4
    return [(top, min(height, top + step + repeated)) for top in range(0, height - repeated, step)]


def saved(image: Image.Image, beside: Path) -> dict[str, Any]:
    """Write the slices for the model and the small picture for the traveler. Nothing else of the original is kept: no
    place, no time, no name of a phone."""
    digest, size = hashlib.sha256(), 0
    cuts = slices(*image.size)
    for number, (top, bottom) in enumerate(cuts):
        out = io.BytesIO()
        (image if len(cuts) == 1 else image.crop((0, top, image.width, bottom))).save(out, "JPEG", quality=85)
        beside.with_name(f"{beside.name}-{number}.jpg").write_bytes(out.getvalue())
        digest.update(out.getvalue())
        size += out.tell()
    kept = beside.with_name(f"{beside.name}.jpg")
    smaller(image, min(KEPT_WIDTH / image.width, KEPT_HEIGHT / image.height)).save(kept, "JPEG", quality=80)
    return {"digest": digest.hexdigest(), "slices": len(cuts), "size": size + kept.stat().st_size}


# --- documents -------------------------------------------------------------------------------------------------------


def pdf(path: Path, name: str) -> Iterator[Page]:
    import pypdfium2

    try:
        document = pypdfium2.PdfDocument(path)
    except pypdfium2.PdfiumError as error:
        raise Refused("encrypted" if error.err_code == pypdfium2.raw.FPDF_ERR_PASSWORD else "unreadable") from None
    with document:
        for index in range(len(document)):
            yield Page(name, "page", partial(pdf_page, document, index))


def pdf_page(document: Any, index: int, beside: Path) -> dict[str, Any]:
    """Drawn, not read: a scan has no text, and in a designed guide the text layer is in no order."""
    page = document[index]
    try:
        width, height = page.get_size()
        scale = min(READ_SIDE / max(1.0, min(width, height)), (MAX_PIXELS / 2 / max(1.0, width * height)) ** 0.5)
        return saved(page.render(scale=scale).to_pil().convert("RGB"), beside)
    finally:
        page.close()


def docx(archive: zipfile.ZipFile, path: Path, name: str, room: Room) -> Iterator[Page]:
    """The words, then the pictures between them."""
    copy = path.with_name(f"{path.name}.xml")
    try:
        with archive.open("word/document.xml") as file, copy.open("wb") as target:
            room.copy(file, target)
        words, length = [], 0
        for _, element in ElementTree.iterparse(copy):
            word = {"t": element.text or "", "tab": "\t", "br": "\n", "p": "\n"}.get(element.tag.rpartition("}")[2])
            element.clear()
            if word:
                words.append(word)
                if (length := length + len(word)) > MAX_TEXT:
                    raise Refused("text_too_long")
    finally:
        copy.unlink(missing_ok=True)
    yield from text_pages("".join(words), name)
    pictures = [member for member in archive.infolist() if member.filename.startswith("word/media/")]
    for number, member in enumerate(sorted(pictures, key=lambda member: natural(member.filename))):
        with archive.open(member) as file:
            if kind_of(file.read(1024)) != "image":
                continue  # a drawing in Office's own format
        copy = path.with_name(f"{path.name}.{number}")
        try:
            yield Page(name, "image", partial(unpacked_picture, archive, member, copy, room))
        finally:
            copy.unlink(missing_ok=True)


def text(path: Path, name: str) -> Iterator[Page]:
    if path.stat().st_size > MAX_TEXT:
        raise Refused("text_too_long")
    raw = path.read_bytes()
    encodings = ("utf-16",) if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            words = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise Refused("unsupported")
    if re.search(r"<(?:!doctype\s+html|html|head|body)\b", words[:4096], re.I):
        from tripwright.providers.pages import page_text

        words = page_text(words, "text/html")
    yield from text_pages(words, name)


def text_pages(words: str, name: str) -> Iterator[Page]:
    for piece in pieces(clean(words)):
        yield Page(name, "text", partial(as_text, piece))


def as_text(piece: str, _beside: Path) -> dict[str, Any]:
    return {"text": piece, "digest": hashlib.sha256(piece.encode()).hexdigest(), "slices": 0, "size": 0}


# --- the process -----------------------------------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path, help="an existing directory; pages are written as <number>.jpg and <number>-<slice>.jpg")
    parser.add_argument("--name", default="")
    parser.add_argument("--after", type=int, default=0, help="skip this many pages")
    parser.add_argument("--unpacked", type=int, required=True, help="bytes the file may unpack to")
    asked = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    resource.setrlimit(resource.RLIMIT_CPU, (SECONDS, SECONDS))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.nice(10)  # the pages people are waiting for go first
    Path("/proc/self/oom_score_adj").write_text("1000")  # and if memory runs out, it is this process that ends

    def say(**line: Any) -> None:
        print(json.dumps(line), flush=True)

    try:
        for number, page in enumerate(pages_of(asked.source, asked.name, Room(asked.unpacked)), 1):
            if number <= asked.after:
                continue
            told = {"n": number, "name": page.name, "unit": page.unit}
            say(begun=number, **told)
            try:
                made = page.make(asked.out / str(number))
            except Stop:
                raise
            except Exception as error:  # a decoder may raise anything
                made = {"error": "image_too_large" if isinstance(error, MemoryError) else code_of(error), "why": type(error).__name__}
            say(**told, **made)
        say(end=True)
    except Exception as error:
        say(end=True, error=code_of(error), why=type(error).__name__)


if __name__ == "__main__":
    sys.exit(main())
