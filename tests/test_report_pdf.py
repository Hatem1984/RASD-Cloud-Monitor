"""No-network PDF conversion and MIME regression tests."""
import io
import shutil
import tempfile
import unittest
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch

from docx import Document
from PIL import Image, ImageDraw
from report_pdf import attach_report_pair, prepare_report_pair, render_report_pdf


class ReportPDFTests(unittest.TestCase):
    def test_bad_word_holds(self):
        with self.assertRaisesRegex(RuntimeError, "report_pdf_integrity_hold"):
            render_report_pdf(b"not Word")

    def test_mismatched_prepared_pair_rejected_before_mime(self):
        msg = EmailMessage()
        msg.set_content("offline")
        with self.assertRaisesRegex(RuntimeError, "report_pdf_integrity_hold"):
            attach_report_pair(msg, b"new", "report.docx",
                               prepared_pair=(b"old", b"%PDF-fixture"))
        self.assertEqual(list(msg.iter_attachments()), [])

    def test_conversion_failure_never_attaches_partial_pair(self):
        msg = EmailMessage()
        msg.set_content("offline")
        with patch("report_pdf.render_report_pdf",
                   side_effect=RuntimeError("report_pdf_integrity_hold")):
            with self.assertRaisesRegex(RuntimeError, "report_pdf_integrity_hold"):
                attach_report_pair(msg, b"word", "report.docx")
        self.assertEqual(list(msg.iter_attachments()), [])

    @unittest.skipUnless(all(shutil.which(x) for x in
        ("libreoffice", "pdfinfo", "pdftotext", "pdfimages", "pdftoppm")),
        "actual PDF tooling not installed")
    def test_real_arabic_word_and_image_roundtrip_without_mail(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "report.docx"
            doc = Document()
            doc.add_paragraph("رصد — اختبار اصطناعي بدون إرسال")
            img = Image.new("RGB", (250, 140), "white")
            ImageDraw.Draw(img).rectangle((20, 20, 230, 120), fill="blue")
            data = io.BytesIO()
            img.save(data, "PNG")
            data.seek(0)
            doc.add_picture(data)
            doc.save(path)
            pair = prepare_report_pair(path)
            msg = EmailMessage()
            msg.set_content("offline only")
            attach_report_pair(msg, path.read_bytes(), path.name, prepared_pair=pair)
            restored = BytesParser(policy=policy.default).parsebytes(msg.as_bytes())
            parts = list(restored.iter_attachments())
            self.assertEqual(len(parts), 2)
            self.assertEqual(parts[0].get_payload(decode=True), path.read_bytes())
            self.assertEqual(parts[1].get_filename(), "report.pdf")
            self.assertEqual(parts[1].get_content_type(), "application/pdf")
            self.assertEqual(parts[1].get_payload(decode=True), pair[1])
            self.assertTrue(pair[1].startswith(b"%PDF-"))


if __name__ == "__main__":
    unittest.main()
