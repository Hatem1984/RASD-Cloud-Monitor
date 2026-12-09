"""Private DOCX-to-PDF conversion for report email; no network or delivery."""
from __future__ import annotations

from datetime import datetime
from io import BytesIO
from pathlib import Path
import re
import subprocess
import tempfile
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from docx import Document
from PIL import Image

MAX_PAIR_BYTES = 17_000_000  # conservative bound before MIME base64 overhead

HOURLY_REPORT_STEM = "RASD-News-With-Original-Screenshots"
CAIRO = ZoneInfo("Africa/Cairo")


def delivered_filename(filename: str, *, now: datetime | None = None) -> str:
    """Stamp the hourly report's delivery name with its Cairo date and hour.

    Every hourly alert carries the same Word and PDF, so an unstamped name makes
    a phone overwrite one download or reopen an older copy of the same name.
    Only the delivery name changes; the document bytes and the subject do not.
    """
    path = Path(filename)
    if path.stem != HOURLY_REPORT_STEM:
        return path.name
    moment = now or datetime.now(CAIRO)
    if moment.tzinfo is None:
        raise ValueError("delivered_filename_requires_timezone")
    return (f"{HOURLY_REPORT_STEM}-"
            f"{moment.astimezone(CAIRO):%Y-%m-%d-%H%M}{path.suffix}")


def _run(args: list[str], timeout: int = 90) -> bytes:
    return subprocess.run(args, check=True, capture_output=True,
                          timeout=timeout).stdout


def render_report_pdf(word: bytes) -> bytes:
    """Render the exact DOCX bytes; fail closed on an unreadable PDF."""
    try:
        if not word or len(word) >= MAX_PAIR_BYTES:
            raise ValueError("word size")
        with ZipFile(BytesIO(word)) as archive:
            if archive.testzip() is not None:
                raise ValueError("word CRC")
        doc = Document(BytesIO(word))
        with tempfile.TemporaryDirectory(prefix="rasd-private-pdf-") as scratch:
            root = Path(scratch)
            source = root / "report.docx"
            source.write_bytes(word)
            _run(["libreoffice", "-env:UserInstallation=" + (root / "profile").as_uri(),
                  "--headless", "--convert-to", "pdf:writer_pdf_Export",
                  "--outdir", str(root), str(source)])
            path = root / "report.pdf"
            payload = path.read_bytes()
            if not payload.startswith(b"%PDF-") or len(word) + len(payload) > MAX_PAIR_BYTES:
                raise ValueError("pdf format or size")
            info = _run(["pdfinfo", str(path)]).decode("utf-8", errors="replace")
            pages = re.search(r"^Pages:\s+(\d+)$", info, re.M)
            if not pages or int(pages.group(1)) < 1 or not re.search(r"^Encrypted:\s+no\b", info, re.M):
                raise ValueError("pdf pages or encryption")
            text = _run(["pdftotext", "-layout", str(path), "-"]).decode("utf-8")
            if not any(c.isalnum() for c in text):
                raise ValueError("pdf text missing")
            images = _run(["pdfimages", "-list", str(path)]).decode("utf-8")
            image_count = sum(bool(re.match(r"^\s*\d+\s+\d+\s+image\s", row))
                              for row in images.splitlines())
            if image_count < len(doc.inline_shapes):
                raise ValueError("pdf images missing")
            _run(["pdftoppm", "-r", "36", "-gray", "-png", str(path), str(root / "page")])
            rasters = list(root.glob("page-*.png"))
            if len(rasters) != int(pages.group(1)):
                raise ValueError("pdf raster count")
            for raster in rasters:
                with Image.open(raster) as image:
                    if image.convert("L").getextrema()[0] >= 250:
                        raise ValueError("blank pdf page")
            return payload
    except Exception:
        # Do not expose report text, local paths or renderer stderr in public logs.
        raise RuntimeError("report_pdf_integrity_hold") from None


def prepare_report_pair(path: Path) -> tuple[bytes, bytes]:
    """Complete conversion before any durable delivery reservation."""
    try:
        word = path.read_bytes()
    except OSError:
        raise RuntimeError("report_pdf_integrity_hold") from None
    return word, render_report_pdf(word)


def attach_report_pair(message, word: bytes, filename: str,
                       *, prepared_pair: tuple[bytes, bytes] | None = None) -> None:
    """One message, exact original Word and its validated PDF derivative."""
    if prepared_pair is None:
        pdf = render_report_pdf(word)
    else:
        original, pdf = prepared_pair
        if original != word or not pdf.startswith(b"%PDF-") or len(word) + len(pdf) > MAX_PAIR_BYTES:
            raise RuntimeError("report_pdf_integrity_hold")
    name = delivered_filename(filename)
    message.add_attachment(word, maintype="application",
                           subtype="vnd.openxmlformats-officedocument.wordprocessingml.document",
                           filename=name)
    message.add_attachment(pdf, maintype="application", subtype="pdf",
                           filename=Path(name).with_suffix(".pdf").name)
