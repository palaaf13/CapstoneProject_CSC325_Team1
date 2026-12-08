"""The file checks in attachments.py. No database: bytes in, CleanFile or an error out."""

import io
import zipfile
import zlib

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.community.attachments import clean_bytes, clean_upload, safe_filename


# -- builders ----------------------------------------------------------------
def make_pdf(extra: bytes = b"") -> bytes:
    return (
        b"%PDF-1.7\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        + extra
        + b"\ntrailer << /Root 1 0 R >>\n%%EOF\n"
    )


def make_image(fmt: str, exif: bool = False) -> bytes:
    img = Image.new("RGB", (40, 20), "red")
    out = io.BytesIO()
    kwargs = {}
    if exif:
        data = Image.Exif()
        data[0x010F] = "SecretPhoneMaker"  # Make
        data[0x0112] = 6  # Orientation: rotate 90
        kwargs["exif"] = data.tobytes()
    img.save(out, fmt, **kwargs)
    return out.getvalue()


def make_office(main_part: str, extra: dict[str, bytes] | None = None, ct: bytes = b"") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", b"<Types>" + ct + b"</Types>")
        z.writestr(main_part, b"<doc/>")
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return out.getvalue()


# -- accepted ----------------------------------------------------------------
def test_a_plain_pdf_is_accepted():
    clean = clean_bytes("Midterm Notes.pdf", make_pdf())
    assert clean.content_type == "application/pdf"
    assert clean.filename == "Midterm Notes.pdf"
    assert len(clean.sha256) == 64


@pytest.mark.parametrize(
    ("fmt", "name", "ctype"),
    [
        ("PNG", "a.png", "image/png"),
        ("JPEG", "a.jpg", "image/jpeg"),
        ("WEBP", "a.webp", "image/webp"),
    ],
)
def test_images_are_accepted(fmt, name, ctype):
    assert clean_bytes(name, make_image(fmt)).content_type == ctype


def test_photo_metadata_is_removed_and_rotation_applied():
    clean = clean_bytes("board.jpg", make_image("JPEG", exif=True))
    assert b"SecretPhoneMaker" not in clean.data
    with Image.open(io.BytesIO(clean.data)) as img:
        assert not img.getexif()
        assert img.size == (20, 40)  # The 90° orientation was applied, not lost.


def test_text_and_markdown_are_accepted():
    assert clean_bytes("notes.md", "# Week 3\nBig-O ✓\n".encode()).content_type.startswith(
        "text/plain"
    )


@pytest.mark.parametrize(
    ("name", "part"), [("a.docx", "word/document.xml"), ("a.pptx", "ppt/presentation.xml")]
)
def test_plain_office_files_are_accepted(name, part):
    assert clean_bytes(name, make_office(part)).filename == name


# -- refused -----------------------------------------------------------------
@pytest.mark.parametrize("name", ["x.html", "x.svg", "x.exe", "x.js", "x.zip", "x", "x.docm"])
def test_unlisted_extensions_are_refused(name):
    with pytest.raises(ValidationError):
        clean_bytes(name, b"anything")


def test_html_renamed_to_pdf_is_refused():
    with pytest.raises(ValidationError, match="isn't really a PDF"):
        clean_bytes("notes.pdf", b"<html><script>alert(1)</script></html>")


def test_a_pdf_renamed_to_png_is_refused():
    with pytest.raises(ValidationError):
        clean_bytes("notes.png", make_pdf())


@pytest.mark.parametrize(
    "payload",
    [
        b"/OpenAction << /S /JavaScript /JS (app.alert(1)) >>",
        b"/J#61vaScript (x)",  # Hex-escaped name.
        b"/Launch << /F (cmd.exe) >>",
        b"/EmbeddedFiles << >>",
        b"/AA << /O 3 0 R >>",
    ],
)
def test_pdfs_with_active_content_are_refused(payload):
    with pytest.raises(ValidationError, match="scripts"):
        clean_bytes("x.pdf", make_pdf(payload))


def test_a_script_hidden_in_a_compressed_stream_is_found():
    hidden = zlib.compress(b"<< /S /JavaScript /JS (app.alert(1)) >>")
    payload = b"5 0 obj << /Type /ObjStm /Filter /FlateDecode >> stream\n" + hidden + b"endstream"
    with pytest.raises(ValidationError, match="scripts"):
        clean_bytes("x.pdf", make_pdf(payload))


def test_a_pdf_that_only_sets_its_opening_view_is_fine():
    assert clean_bytes("x.pdf", make_pdf(b"/OpenAction [3 0 R /Fit]"))


def test_a_truncated_pdf_is_refused():
    with pytest.raises(ValidationError, match="incomplete"):
        clean_bytes("x.pdf", b"%PDF-1.7\n1 0 obj")


@pytest.mark.parametrize(
    "extra",
    [
        {"word/vbaProject.bin": b"macro"},
        {"word/activeX/activeX1.xml": b"<x/>"},
        {"word/embeddings/oleObject1.bin": b"ole"},
        {"../../evil.txt": b"escape"},
    ],
)
def test_office_files_with_macros_objects_or_bad_paths_are_refused(extra):
    with pytest.raises(ValidationError):
        clean_bytes("x.docx", make_office("word/document.xml", extra))


def test_a_macro_enabled_content_type_is_refused():
    data = make_office("word/document.xml", ct=b"application/vnd.ms-word.document.macroEnabled")
    with pytest.raises(ValidationError, match="macros"):
        clean_bytes("x.docx", data)


def test_a_zip_bomb_is_refused():
    data = make_office("word/document.xml", {"word/big.xml": b"0" * (20 * 1024 * 1024)})
    with pytest.raises(ValidationError, match="damaged"):
        clean_bytes("x.docx", data)


def test_a_random_zip_named_docx_is_refused():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("payload.exe", b"MZ")
    with pytest.raises(ValidationError):
        clean_bytes("x.docx", out.getvalue())


def test_binary_named_txt_is_refused():
    with pytest.raises(ValidationError):
        clean_bytes("x.txt", b"MZ\x90\x00\x03\x00\x00\x00")


def test_a_fake_image_is_refused():
    with pytest.raises(ValidationError):
        clean_bytes("x.png", b"\x89PNG\r\n\x1a\n" + b"not really an image")


def test_oversized_uploads_are_refused_before_reading(settings):
    settings.NOTES_MAX_FILE_BYTES = 10
    upload = SimpleUploadedFile("x.txt", b"x" * 11, content_type="text/plain")
    with pytest.raises(ValidationError, match="larger than"):
        clean_upload(upload)


def test_the_browsers_content_type_is_ignored():
    upload = SimpleUploadedFile("x.txt", b"hello", content_type="text/html")
    assert clean_upload(upload).content_type == "text/plain; charset=utf-8"


# -- names -------------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "ext", "expected"),
    [
        ("../../etc/passwd.txt", ".txt", "passwd.txt"),
        ("C:\\Users\\me\\notes.pdf", ".pdf", "notes.pdf"),
        ("invoice.pdf.exe.pdf", ".pdf", "invoice_pdf_exe.pdf"),
        ('a";b\r\n.pdf', ".pdf", "a_b.pdf"),
        ("evil\u202egnp.pdf", ".pdf", "evil_gnp.pdf"),  # Right-to-left override.
        (".pdf", ".pdf", "notes.pdf"),
    ],
)
def test_file_names_are_rebuilt_safely(raw, ext, expected):
    assert safe_filename(raw, ext) == expected


def test_long_names_are_trimmed():
    assert len(safe_filename("a" * 500 + ".pdf", ".pdf")) == 100
