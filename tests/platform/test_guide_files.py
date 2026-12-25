"""One uploaded file becomes pages, and a file that is broken or meant to break something harms at most itself.

The unpacking process is started the way the site starts it. All pictures are drawn here.
"""
from __future__ import annotations

import io
import json
import os
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest
from guide_pictures import WIDTH, Colors, bound, drawn, word, zipped
from PIL import Image

HEIC = Path(__file__).parents[1] / "fixtures" / "guides" / "red_over_blue.heic"
MB = 1024 * 1024
COLORS = Colors()


@pytest.fixture
def unpack(tmp_path):
    """Pages of a file, and why the file as a whole ended early."""
    out = tmp_path / "out"
    out.mkdir()

    def run(content: bytes, *, name: str = "guide", after: int = 0, unpacked: int = 50 * MB) -> tuple[list[dict], str]:
        source = out / "original"
        source.write_bytes(content)
        done = subprocess.run([sys.executable, "-I", "-m", "tripwright.platform.guides.unpack", str(source), str(out), "--name", name,
                               "--after", str(after), "--unpacked", str(unpacked)],
                              capture_output=True, text=True, env={"PATH": os.environ["PATH"]}, timeout=120)
        lines = [json.loads(line) for line in done.stdout.splitlines()]
        assert done.returncode == 0 and lines, done.stderr
        end = lines.pop()
        assert end.pop("end")
        begun = [line["begun"] for line in lines if "begun" in line]
        pages = [line for line in lines if "begun" not in line]
        assert begun == [page["n"] for page in pages]
        assert not list(out.glob("original.*")), "a copy was left"
        return pages, end.get("error", "")

    run.out = out
    return run


def errors(pages: list[dict]) -> dict[str, str]:
    return {page["name"]: page.get("error", "") for page in pages}


# --- what can be sent ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["PNG", "JPEG", "WEBP", "GIF"])
def test_a_picture_is_known_by_its_content_whatever_it_is_called(unpack, kind):
    pages, error = unpack(drawn(COLORS, "one\ntwo", kind=kind), name="notes.txt")
    assert not error and [(page["unit"], page["slices"]) for page in pages] == [("image", 1)]
    with Image.open(unpack.out / "1.jpg") as kept:
        assert kept.size == (WIDTH, 120)


def test_a_photo_of_an_iphone_is_read(unpack):
    pages, _ = unpack(HEIC.read_bytes(), name="IMG_0001.HEIC")
    assert errors(pages) == {"IMG_0001.HEIC": ""}
    with Image.open(unpack.out / "1.jpg") as kept:
        top, bottom = kept.getpixel((32, 8)), kept.getpixel((32, 40))
    assert top[0] > 150 > top[2] and bottom[2] > 150 > bottom[0]


def test_the_pages_of_a_pdf_are_drawn(unpack):
    pages, error = unpack(bound([drawn(COLORS, "one"), drawn(COLORS, "two")]))
    assert not error and [(page["n"], page["unit"]) for page in pages] == [(1, "page"), (2, "page")]


def test_a_document_gives_its_words_and_then_its_pictures(unpack):
    pages, _ = unpack(word("Day one\nThe old mill", [drawn(COLORS, "one")]))
    assert [page["unit"] for page in pages] == ["text", "image"] and pages[0]["text"] == "Day one\nThe old mill"


@pytest.mark.parametrize("content, text", [
    ("老磨坊\r\n周一休息".encode("gb18030"), "老磨坊\n周一休息"),
    ("The old mill\u0007  is   shut".encode("utf-16"), "The old mill is shut"),
    (b"<!doctype html><html><body><script>steal()</script><h1>The old mill</h1><p>Shut on Mondays</p></body></html>", "Shut on Mondays"),
])
def test_text_is_read_in_the_encodings_people_send(unpack, content, text):
    pages, _ = unpack(content, name="x.jpg")
    assert len(pages) == 1 and text in pages[0]["text"] and "steal" not in pages[0]["text"]


def test_long_text_is_cut_where_the_writer_paused(unpack):
    day = "Walk along the river. " * 90
    pages, _ = unpack(f"{day}\n\n{day}\n\n{day}".encode())
    assert [page["text"] for page in pages] == [day.strip()] * 3


def test_an_archive_is_read_in_the_order_of_its_names_with_an_archive_in_it(unpack):
    inner = zipped({"b10.png": drawn(COLORS, "four"), "b9.png": drawn(COLORS, "three")})
    pages, error = unpack(zipped({
        "trip/a10.png": drawn(COLORS, "two"), "trip/a2.png": drawn(COLORS, "one"), "__MACOSX/trip/._a2.png": b"x", ".DS_Store": b"x",
        "trip/b.zip": inner, "trip/c.txt": b"The old mill"}))
    assert not error and [page["name"] for page in pages] == ["a2.png", "a10.png", "b9.png", "b10.png", "c.txt"]
    again, _ = unpack(zipped({"trip/a10.png": drawn(COLORS, "two"), "trip/a2.png": drawn(COLORS, "one")}), after=1)
    assert [(page["n"], page["name"]) for page in again] == [(2, "a10.png")]


def test_names_written_by_a_chinese_computer_are_shown_as_they_were(unpack):
    pages, _ = unpack(_old_zip("布拉格.png".encode("gb18030"), drawn(COLORS, "one")))
    assert [page["name"] for page in pages] == ["布拉格.png"]


def _old_zip(name: bytes, content: bytes) -> bytes:
    """An archive with one file whose name carries no mark of its encoding, as older programs write it."""
    crc, size = zlib.crc32(content), len(content)
    local = struct.pack("<4s5H3L2H", b"PK\3\4", 20, 0, 0, 0, 33, crc, size, size, len(name), 0) + name + content
    central = struct.pack("<4s6H3L5H2L", b"PK\1\2", 20, 20, 0, 0, 0, 33, crc, size, size, len(name), 0, 0, 0, 0, 0, 0) + name
    return local + central + struct.pack("<4s4H2LH", b"PK\5\6", 0, 0, 1, 1, len(central), len(local), 0)


# --- tall and large pictures -------------------------------------------------------------------------------------------


def test_a_tall_picture_is_cut_into_slices_that_repeat_a_strip(unpack):
    lines = [f"line {number}" for number in range(40)]
    pages, _ = unpack(drawn(COLORS, "\n".join(lines)))
    assert pages[0]["slices"] == 4
    heights = []
    for number in range(4):
        with Image.open(unpack.out / f"1-{number}.jpg") as piece:
            heights.append(piece.height)
    assert heights[:3] == [2 * WIDTH] * 3 and sum(heights) == 40 * 60 + 3 * WIDTH // 4


def test_a_photo_taken_sideways_is_turned_and_loses_where_it_was_taken(unpack):
    image = Image.new("RGB", (200, 100), "red")
    image.paste("blue", (0, 0, 100, 100))
    exif = Image.Exif()
    exif[0x0112] = 6  # to be turned a quarter to the right
    exif[0x010E] = "Nora at the bay"
    out = io.BytesIO()
    image.save(out, "JPEG", exif=exif)
    unpack(out.getvalue())
    with Image.open(unpack.out / "1.jpg") as kept:
        assert kept.size == (100, 200) and kept.getpixel((50, 20))[2] > 150
    assert all(b"Nora" not in path.read_bytes() for path in unpack.out.glob("1*.jpg"))


def _png_of(width: int, height: int) -> bytes:
    """A few hundred bytes that decode to a picture of this size."""
    def chunk(kind: bytes, content: bytes) -> bytes:
        return struct.pack(">L", len(content)) + kind + content + struct.pack(">L", zlib.crc32(kind + content))
    packer = zlib.compressobj(9)
    row = bytes(1 + width // 8)
    rows = b"".join(packer.compress(row * 64) for _ in range(min(height, 40_000) // 64)) + packer.flush()
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">LLBBBBB", width, height, 1, 0, 0, 0, 0)) + chunk(b"IDAT", rows) + chunk(b"IEND", b"")


@pytest.mark.parametrize("size", [(40_000, 40_000), (8_000, 8_000), (10, 4_000_000)])
def test_a_small_file_with_too_many_pixels_is_refused_before_it_is_decoded(unpack, size):
    pages, _ = unpack(zipped({"a.png": _png_of(*size), "b.png": drawn(COLORS, "one")}))
    assert errors(pages) == {"a.png": "image_too_large", "b.png": ""}


# --- files meant to break something ----------------------------------------------------------------------------------------


def test_an_archive_cannot_write_outside_its_folder(unpack, tmp_path):
    pages, _ = unpack(zipped({"../../escaped.png": drawn(COLORS, "one"), "/etc/escaped.txt": b"The old mill",
                              "..\\escaped.zip": zipped({"../x.txt": b"Inside"})}))
    assert [(page["n"], page["name"], "error" in page) for page in pages] == [
        (1, "escaped.png", False), (2, "x.txt", False), (3, "escaped.txt", False)]
    assert {path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")} == {"out", "out/original", "out/1.jpg", "out/1-0.jpg"}


def test_an_archive_that_unpacks_to_too_much_stops_there(unpack):
    bomb = zipped({"a.txt": b"The old mill", "b.txt": b" " * (30 * MB), "c.txt": b"Never reached"})
    assert len(bomb) < MB
    pages, error = unpack(bomb, unpacked=20 * MB)
    assert error == "unpacks_too_large" and errors(pages) == {"a.txt": ""}


def test_a_document_that_unpacks_to_too_much_stops_there(unpack):
    pages, error = unpack(word("x" * 30 * MB), unpacked=20 * MB)
    assert (pages, error) == ([], "unpacks_too_large")
    pages, error = unpack(word("x" * 5 * MB))
    assert (pages, error) == ([], "text_too_long")


def test_words_that_expand_to_more_words_are_not_expanded(unpack):
    entities = "".join(f'<!ENTITY a{n} "{f"&a{n - 1};" * 10 if n else "ha" * 50}">' for n in range(12))
    space = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    pages, error = unpack(zipped({"word/document.xml": f'<!DOCTYPE d [{entities}]><w:document xmlns:w="{space}"><w:t>&a11;</w:t></w:document>'.encode()}))
    assert (pages, error) == ([], "unreadable")


def _locked_zip() -> bytes:
    """The mark that says a file needs a password, set on an ordinary archive."""
    raw = bytearray(zipped({"a.png": drawn(COLORS, "one")}))
    raw[6] |= 1
    raw[raw.index(b"PK\1\2") + 8] |= 1
    return bytes(raw)


LOCKED_PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
              b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n4 0 obj<</Filter/Standard/V 1/R 2/P -4/O<" + b"11" * 32 + b">/U<" + b"22" * 32 +
              b">>>endobj\ntrailer<</Root 1 0 R/Encrypt 4 0 R/ID[<33><33>]/Size 5>>\n")


@pytest.mark.parametrize("content, error", [
    (_locked_zip(), "encrypted"), (LOCKED_PDF, "encrypted"),
    (b"MZ\x90\x00\x03\x00\x00\x00", "unsupported"), (zipped({"[Content_Types].xml": b"", "xl/workbook.xml": b""}), "unsupported"),
    (b"%PDF-1.7 and then nothing", "unreadable"), (b"PK\3\4 and then nothing", "unreadable"), (zipped({}), "empty"), (b"", "empty"),
])
def test_a_file_that_cannot_be_read_says_why(unpack, content, error):
    assert unpack(content, name="guide.png") == ([], error)


def test_a_bad_file_in_an_archive_does_not_keep_the_others(unpack):
    deep = zipped({"deeper.zip": zipped({"deepest.txt": b"x"})})
    whole = drawn(COLORS, "one", kind="JPEG")
    pages, error = unpack(zipped({"a.jpg": whole[:200], "b.zip": deep, "c.zip": _locked_zip(), "d.exe": b"MZ\0\0", "e.pdf": LOCKED_PDF, "f.png": drawn(COLORS, "two")}))
    assert not error and errors(pages) == {"a.jpg": "unreadable", "deeper.zip": "unsupported", "c.zip": "encrypted", "d.exe": "unsupported",
                                           "e.pdf": "encrypted", "f.png": ""}


def test_removing_a_trip_folder_retries_when_a_file_vanishes_during_the_walk(tmp_path, monkeypatch):
    import shutil
    from tripwright.platform.guides import store as guides_store

    folder = tmp_path / "trip"
    (folder / "file").mkdir(parents=True)
    (folder / "file" / "one").write_text("one")
    (folder / "file" / "two").write_text("two")
    real, calls = shutil.rmtree, []

    def racing(path):
        calls.append(path)
        if len(calls) == 1:
            (folder / "file" / "one").unlink()
            raise FileNotFoundError("one vanished while the folder was being removed")
        return real(path)

    monkeypatch.setattr(guides_store.shutil, "rmtree", racing)
    guides_store._remove(folder)
    assert not folder.exists() and len(calls) == 2
