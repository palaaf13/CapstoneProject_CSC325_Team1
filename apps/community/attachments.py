"""
Checking a file someone wants to attach to a Notes post, before it is stored.

Nothing here touches the database: it takes the uploaded bytes and either
returns a ``CleanFile`` that is safe to keep, or raises ``ValidationError``
with a message the form can show. Every rule is an allowlist:

* **The bytes decide the type, not the name or the browser.** A file is only
  accepted if its contents really are one of the allowed formats AND its
  extension matches that format. ``notes.pdf.html`` or an HTML file renamed
  ``notes.pdf`` is refused.
* **Images are re-encoded** with Pillow. That throws away EXIF data (GPS
  location, phone model, the time a photo was taken), applies the phone's
  rotation first so nothing comes out sideways, and destroys anything hidden
  inside the image (a "polyglot" file that is also a script).
* **PDFs with active content are refused**: JavaScript, launch actions,
  auto-run actions, embedded files, forms (XFA) and rich media.
* **Word and PowerPoint files are opened as the zip archives they are**, and
  refused if they hold macros, ActiveX controls or embedded objects, if any
  path tries to escape the archive, or if they would unpack to something huge
  (a "zip bomb").
* **Text files** must be real UTF-8 text with no binary content.
* **File names are rebuilt** from safe characters only, with the extension
  set from the detected type, so a name can never carry a path, a control
  character or a misleading double extension.

How files are *served* matters as much as what is accepted; see
``views.attachment_download``: always a download, never shown inline.
"""

from __future__ import annotations

import hashlib
import io
import re
import unicodedata
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import PurePosixPath

from django.conf import settings
from django.core.exceptions import ValidationError
from django.template.defaultfilters import filesizeformat


@dataclass(frozen=True)
class FileKind:
    label: str  # Shown to students: "PDF", "Image", ...
    content_type: str  # What the download is served as.
    extensions: tuple[str, ...]  # Accepted extensions; the first is used when renaming.


PDF = FileKind("PDF", "application/pdf", (".pdf",))
PNG = FileKind("Image", "image/png", (".png",))
JPEG = FileKind("Image", "image/jpeg", (".jpg", ".jpeg"))
WEBP = FileKind("Image", "image/webp", (".webp",))
TEXT = FileKind("Text", "text/plain; charset=utf-8", (".txt", ".md"))
DOCX = FileKind(
    "Word",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    (".docx",),
)
PPTX = FileKind(
    "PowerPoint",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    (".pptx",),
)

KINDS = (PDF, PNG, JPEG, WEBP, TEXT, DOCX, PPTX)
ALLOWED_EXTENSIONS = tuple(ext for kind in KINDS for ext in kind.extensions)
# For the file picker's accept="" attribute. A convenience only; the server decides.
ACCEPT_ATTR = ",".join(ALLOWED_EXTENSIONS)
LABEL_BY_CONTENT_TYPE = {kind.content_type: kind.label for kind in KINDS}

MAX_FILENAME_LENGTH = 100
# Images: refuse anything that would decode to more pixels than a 50 MP photo.
# Pillow's own decompression-bomb guard is set to the same limit while we work.
MAX_IMAGE_PIXELS = 50_000_000
# Office files: limits on what the zip may unpack to.
MAX_ZIP_ENTRIES = 2_000
MAX_ZIP_UNPACKED_BYTES = 60 * 1024 * 1024
MAX_ZIP_RATIO = 100

GENERIC_REFUSAL = (
    "That file type isn't allowed. Attach a PDF, an image (PNG, JPG, WebP), "
    "a text file (.txt, .md), a Word file (.docx) or a PowerPoint file (.pptx)."
)


@dataclass(frozen=True)
class CleanFile:
    """An upload that passed every check, ready to store."""

    filename: str
    content_type: str
    data: bytes
    sha256: str

    @property
    def size(self) -> int:
        return len(self.data)


# -- entry point -------------------------------------------------------------
def clean_upload(uploaded) -> CleanFile:
    """Check one uploaded file (a Django ``UploadedFile``). Raises ValidationError."""
    max_bytes = settings.NOTES_MAX_FILE_BYTES
    # The size the browser claims is checked first, then the real size: never
    # read an unbounded amount.
    if uploaded.size is None or uploaded.size > max_bytes:
        raise ValidationError(_too_big(uploaded.name, max_bytes))
    data = uploaded.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValidationError(_too_big(uploaded.name, max_bytes))
    if not data:
        raise ValidationError(f"“{safe_filename(uploaded.name)}” is empty.")
    return clean_bytes(uploaded.name or "", data)


def clean_bytes(name: str, data: bytes) -> CleanFile:
    """The checks themselves, on raw bytes. Split out so tests need no upload object."""
    ext = PurePosixPath(_basename(name).lower()).suffix
    if ext not in ALLOWED_EXTENSIONS:
        raise ValidationError(GENERIC_REFUSAL)

    kind = _sniff(data, ext)
    if kind is None or ext not in kind.extensions:
        raise ValidationError(
            f"“{safe_filename(name)}” isn't really a {ext[1:].upper()} file, "
            "so it can't be attached."
        )

    if kind in (PNG, JPEG, WEBP):
        data = _reencode_image(data, kind)
        if len(data) > settings.NOTES_MAX_FILE_BYTES:
            raise ValidationError(_too_big(name, settings.NOTES_MAX_FILE_BYTES))
    elif kind is PDF:
        _check_pdf(data)
    elif kind in (DOCX, PPTX):
        _check_office(data, kind)
    elif kind is TEXT:
        _check_text(data)

    return CleanFile(
        filename=safe_filename(name, ext),
        content_type=kind.content_type,
        data=data,
        sha256=hashlib.sha256(data).hexdigest(),
    )


# -- type detection ----------------------------------------------------------
def _sniff(data: bytes, ext: str) -> FileKind | None:
    """What the bytes actually are, from their signature. None if not allowed."""
    head = data[:16]
    # A PDF may have a little junk before the header; readers allow 1 KB.
    if b"%PDF-" in data[:1024]:
        return PDF
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG
    if head.startswith(b"\xff\xd8\xff"):
        return JPEG
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return WEBP
    if head.startswith(b"PK\x03\x04"):
        if ext == ".docx":
            return DOCX
        if ext == ".pptx":
            return PPTX
        return None
    if ext in TEXT.extensions:
        return TEXT
    return None


# -- images ------------------------------------------------------------------
def _reencode_image(data: bytes, kind: FileKind) -> bytes:
    from PIL import Image, ImageOps, UnidentifiedImageError

    previous_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()  # Structural check; the image can't be used after this.
        with Image.open(io.BytesIO(data)) as img:
            if img.width * img.height > MAX_IMAGE_PIXELS:
                raise ValidationError("That image is too large (over 50 megapixels).")
            fmt = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}[
                kind.content_type
            ]
            if img.format != fmt:
                raise ValidationError(GENERIC_REFUSAL)
            img.seek(0)  # Animated images: keep the first frame only.
            img = ImageOps.exif_transpose(img)  # Apply rotation before EXIF is dropped.
            out = io.BytesIO()
            if fmt == "JPEG":
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                img.save(out, "JPEG", quality=88, optimize=True)
            elif fmt == "PNG":
                if img.mode not in ("RGB", "RGBA", "L", "LA", "P"):
                    img = img.convert("RGBA")
                img.save(out, "PNG", optimize=True)
            else:
                img.save(out, "WEBP", quality=88)
            # No exif=, icc_profile= or pnginfo= arguments: none of the
            # original's metadata is carried over.
            return out.getvalue()
    except ValidationError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError, SyntaxError):
        raise ValidationError("That image is damaged or isn't a real image file.") from None
    finally:
        Image.MAX_IMAGE_PIXELS = previous_limit


# -- PDFs --------------------------------------------------------------------
# Names that make a PDF do something when opened, rather than just show pages.
_PDF_ACTIVE = re.compile(
    rb"/(JavaScript|JS|Launch|EmbeddedFiles?|RichMedia|XFA|AA|SubmitForm|ImportData|GoToE)"
    rb"(?![A-Za-z0-9])"
)
_PDF_NAME_ESCAPE = re.compile(rb"#([0-9A-Fa-f]{2})")
_PDF_STREAM = re.compile(rb"stream\r?\n(.*?)endstream", re.S)
# Total bytes we are willing to inflate while looking inside compressed streams.
MAX_PDF_INFLATE_BYTES = 40 * 1024 * 1024


def _pdf_has_active_content(chunk: bytes) -> bool:
    # PDF names may hide letters as #xx escapes (/J#61vaScript): undo them first.
    normalized = _PDF_NAME_ESCAPE.sub(lambda m: bytes([int(m[1], 16)]), chunk)
    return bool(_PDF_ACTIVE.search(normalized))


def _pdf_inflated_streams(data: bytes):
    """Each Flate-compressed stream, inflated, within a total size budget.

    Modern PDFs pack objects into compressed "object streams", where a script
    would be invisible to a plain byte search.
    """
    budget = MAX_PDF_INFLATE_BYTES
    for match in _PDF_STREAM.finditer(data):
        raw = match[1]
        try:
            inflater = zlib.decompressobj()
            out = inflater.decompress(raw, budget + 1)
        except zlib.error:
            continue  # Not Flate (an image, say): nothing to scan.
        budget -= len(out)
        if budget < 0:
            raise ValidationError("That PDF is too complex to check. Try exporting it again.")
        yield out


def _check_pdf(data: bytes) -> None:
    if b"%%EOF" not in data[-8192:]:
        raise ValidationError("That PDF is incomplete or damaged. Try exporting it again.")
    active = _pdf_has_active_content(data) or any(
        _pdf_has_active_content(chunk) for chunk in _pdf_inflated_streams(data)
    )
    if active:
        raise ValidationError(
            "That PDF contains scripts, forms, or embedded files, which aren't allowed. "
            "Use “Print → Save as PDF” to make a plain copy and attach that."
        )


# -- Word / PowerPoint -------------------------------------------------------
_OFFICE_MAIN_PART = {DOCX: "word/document.xml", PPTX: "ppt/presentation.xml"}
_OFFICE_FORBIDDEN = re.compile(r"(vbaProject|vbaData|activeX|/embeddings/|oleObject)", re.I)


def _check_office(data: bytes, kind: FileKind) -> None:
    damaged = ValidationError(
        f"That {kind.label} file is damaged or isn't a real {kind.label} file."
    )
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ZIP_ENTRIES:
                raise damaged
            names = set()
            unpacked = 0
            for entry in entries:
                name = entry.filename
                if name.startswith(("/", "\\")) or ".." in PurePosixPath(name).parts:
                    raise damaged
                if entry.flag_bits & 0x1:  # Encrypted entry.
                    raise ValidationError(
                        f"Password-protected {kind.label} files can't be attached."
                    )
                if _OFFICE_FORBIDDEN.search(name):
                    raise ValidationError(
                        f"That {kind.label} file contains macros or embedded objects, which "
                        "aren't allowed. Save a plain copy (or export to PDF) and attach that."
                    )
                unpacked += entry.file_size
                if entry.compress_size and entry.file_size / entry.compress_size > MAX_ZIP_RATIO:
                    raise damaged
                names.add(name)
            if unpacked > MAX_ZIP_UNPACKED_BYTES:
                raise damaged
            if "[Content_Types].xml" not in names or _OFFICE_MAIN_PART[kind] not in names:
                raise damaged
            content_types = archive.read("[Content_Types].xml")
            if b"macroEnabled" in content_types or b"vbaProject" in content_types:
                raise ValidationError(
                    f"That {kind.label} file contains macros, which aren't allowed."
                )
    except ValidationError:
        raise
    except (zipfile.BadZipFile, KeyError, OSError, EOFError, ValueError, NotImplementedError):
        raise damaged from None


# -- text --------------------------------------------------------------------
def _check_text(data: bytes) -> None:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationError("Text files must be saved as UTF-8.") from None
    controls = sum(1 for ch in text if unicodedata.category(ch) == "Cc" and ch not in "\t\n\r\f")
    if "\x00" in text or controls > len(text) // 100:
        raise ValidationError("That doesn't look like a text file.")


# -- names -------------------------------------------------------------------
def _basename(name: str) -> str:
    # Browsers on Windows have been known to send the full path.
    return re.split(r"[\\/]", name or "")[-1]


def safe_filename(name: str, extension: str | None = None) -> str:
    """A display/download name built only from safe characters."""
    base = unicodedata.normalize("NFKC", _basename(name))
    stem = base.rpartition(".")[0] if "." in base else base
    ext = extension or PurePosixPath(base).suffix.lower()
    # Letters, digits, space, dot, dash, underscore, parentheses. Everything
    # else (quotes, semicolons, control and bidi characters) becomes "_".
    stem = re.sub(r"[^\w .()\-]", "_", stem, flags=re.UNICODE)
    stem = re.sub(r"[_ ]{2,}", "_", stem).strip(" ._") or "notes"
    stem = stem.replace(".", "_")  # No inner extensions: notes.pdf.exe -> notes_pdf
    return f"{stem[: MAX_FILENAME_LENGTH - len(ext)]}{ext}"


def _too_big(name: str, max_bytes: int) -> str:
    return f"“{safe_filename(name)}” is larger than {filesizeformat(max_bytes)}."
