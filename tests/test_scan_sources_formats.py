from io import BytesIO
import unittest
import zipfile

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from scripts.scan_sources import Fetcher, _detect_document_kind, office_document, scan


def _make_pdf_bytes() -> bytes:
    buf = BytesIO()
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 10 Tf 10 100 Td (SYNTH Scholarship Deadline 2026-12-31) Tj ET")
    page[NameObject("/Contents")] = stream
    writer.write(buf)
    return buf.getvalue()


def _make_docx_bytes(text: str) -> bytes:
    buf = BytesIO()
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
    )
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", xml.encode("utf-8"))
    return buf.getvalue()


def _make_odt_bytes(text: str) -> bytes:
    buf = BytesIO()
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<office:document-content '
        'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
        f"<office:body><office:text><text:p>{text}</text:p></office:text></office:body></office:document-content>"
    )
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("content.xml", xml.encode("utf-8"))
    return buf.getvalue()


def _cfg_for(url: str, *, fmt=None, markers=None):
    src = {
        "id": "src-test",
        "title": "SYNTH test",
        "url": url,
        "body_selector": "main",
        "required_markers": markers or [],
        "pdf_include": [],
        "max_pdfs": 0,
        "review_note": "synthetic",
        "evidence_mode": "short_excerpt",
    }
    if fmt is not None:
        src["format"] = fmt
    return {
        "allowed_hosts": ["example.edu.tw"],
        "max_requests": 10,
        "max_changed_documents": 5,
        "max_pending_candidates": 10,
        "minimum_host_interval_seconds": 0,
        "max_run_seconds": 60,
        "sources": [src],
    }


class ScanSourcesFormatDetectionTests(unittest.TestCase):
    def test_detect_pdf_docx_odt_from_mime_and_magic_bytes(self):
        pdf = b"\xef\xbb\xbf  %PDF-1.7..."
        self.assertEqual(_detect_document_kind(pdf, "application/octet-stream"), "pdf")
        docx = _make_docx_bytes("SYNTH 獎學金辦法")
        self.assertEqual(_detect_document_kind(docx, "application/octet-stream"), "docx")
        odt = _make_odt_bytes("SYNTH 清寒助學金")
        self.assertEqual(_detect_document_kind(odt, "application/octet-stream"), "odt")
        self.assertIsNone(_detect_document_kind(b"\x89PNG\r\n\x1a\n", "image/png"))

    def test_scan_handles_download_route_pdf_docx_odt_and_rejects_png(self):
        routes = {
            "https://example.edu.tw/robots.txt": {"status": 404, "headers": {}, "body": b""},
            "https://example.edu.tw/app/index.php?Action=downloadfile&file=1": {
                "status": 200,
                "headers": {"content-type": "application/octet-stream"},
                "body": _make_pdf_bytes(),
                "url": "https://example.edu.tw/app/index.php?Action=downloadfile&file=1",
            },
            "https://example.edu.tw/files/rule.docx": {
                "status": 200,
                "headers": {"content-type": "application/octet-stream"},
                "body": _make_docx_bytes("SYNTH 獎學金申請日期 2026-12-31"),
                "url": "https://example.edu.tw/files/rule.docx",
            },
            "https://example.edu.tw/files/rule.odt": {
                "status": 200,
                "headers": {"content-type": "application/vnd.oasis.opendocument.text"},
                "body": _make_odt_bytes("SYNTH 博士生獎勵辦法"),
                "url": "https://example.edu.tw/files/rule.odt",
            },
            "https://example.edu.tw/img.png": {
                "status": 200,
                "headers": {"content-type": "image/png"},
                "body": b"\x89PNG\r\n\x1a\n",
                "url": "https://example.edu.tw/img.png",
            },
        }

        def fake_transport(url, headers, max_bytes):
            return routes[url]

        for url, expected_kind, marker in (
            ("https://example.edu.tw/app/index.php?Action=downloadfile&file=1", "pdf", None),
            ("https://example.edu.tw/files/rule.docx", "docx", "獎學金"),
            ("https://example.edu.tw/files/rule.odt", "odt", "博士生"),
        ):
            cfg = _cfg_for(url, markers=[marker] if marker else [])
            fetcher = Fetcher(cfg, transport=fake_transport, sleeper=lambda _: None)
            state, report = scan(cfg, fetcher=fetcher)
            doc = report["documents"][0]
            self.assertEqual(doc["status"], "changed", (url, report))
            self.assertEqual(doc["kind"], expected_kind)
            self.assertIn(url, state["documents"])

        bad_cfg = _cfg_for("https://example.edu.tw/img.png")
        bad_fetcher = Fetcher(bad_cfg, transport=fake_transport, sleeper=lambda _: None)
        _, bad_report = scan(bad_cfg, fetcher=bad_fetcher)
        self.assertEqual(bad_report["documents"][0]["status"], "unexpected_content_type")

    def test_office_document_rejects_entities_and_corrupt_zip(self):
        from scripts.scan_sources import ScanError

        bad_xml = BytesIO()
        with zipfile.ZipFile(bad_xml, "w") as zf:
            zf.writestr("word/document.xml", b"<!DOCTYPE x><x/>")
        with self.assertRaises(ScanError):
            office_document(bad_xml.getvalue(), "docx")
        with self.assertRaises(ScanError):
            office_document(b"not-a-zip", "docx")


if __name__ == "__main__":
    unittest.main()
