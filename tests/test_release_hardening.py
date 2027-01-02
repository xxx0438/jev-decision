"""Release hardening for attachment extraction and quote readiness.

Every file and sentence here is a hand-made test fixture. They are not an evaluation set,
and these tests measure no accuracy.
"""

from __future__ import annotations

import importlib.util
import io
import unittest
import zipfile
from pathlib import Path

from jev.attachments import extract_bytes
from jev.attachments.fields import FieldCollector, extract_from_lines
from jev.engine import JevEngine
from jev.quote_rules import RULES

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "attachments"
HAS_PYPDF = importlib.util.find_spec("pypdf") is not None


def _fields_empty(result) -> bool:
    return all(not values for values in result["fields"].values()) and result["line_items"] == []


def _classify(body: str, **email):
    return JevEngine().decide(
        "inquiry_classification",
        {"email": {"subject": "RFQ", "body": body, "sender": "buyer@example.com", **email}},
    )["decision"]


class TestAttachmentFailClosed(unittest.TestCase):
    def test_image_only_pdf_returns_no_text_and_no_fields(self):
        if not HAS_PYPDF:
            self.skipTest("pypdf is not installed")
        result = extract_bytes((FIXTURES / "TEST_FIXTURE_scan.pdf").read_bytes(), "TEST_FIXTURE_scan.pdf")
        self.assertEqual(result["status"], "no_text")
        self.assertEqual(result["error"]["code"], "no_text_layer")
        self.assertTrue(_fields_empty(result))
        self.assertFalse(any(result["quote_hints"].values()))

    def test_image_without_ocr_returns_no_text_and_no_fields(self):
        result = extract_bytes((FIXTURES / "TEST_FIXTURE_scan.png").read_bytes(), "TEST_FIXTURE_scan.png")
        self.assertEqual((result["status"], result["error"]["code"]), ("no_text", "image_without_ocr"))
        self.assertTrue(_fields_empty(result))

    @unittest.skipUnless(HAS_PYPDF, "pypdf is not installed")
    def test_password_protected_pdf_is_encrypted_and_unread(self):
        import pypdf

        reader = pypdf.PdfReader(io.BytesIO((FIXTURES / "TEST_FIXTURE_rfq_en.pdf").read_bytes()))
        writer = pypdf.PdfWriter()
        writer.append(reader)
        writer.encrypt("fixture-password")
        buffer = io.BytesIO()
        writer.write(buffer)
        result = extract_bytes(buffer.getvalue(), "TEST_FIXTURE_locked.pdf")
        self.assertEqual(result["status"], "encrypted")
        self.assertEqual(result["error"]["code"], "encrypted_document")
        self.assertTrue(_fields_empty(result))

    def test_oversized_file_is_rejected_before_any_field_is_read(self):
        result = extract_bytes(b"Quantity: 500 pcs\n" + b"x" * 200, "rfq.txt", limits=__import__(
            "jev.attachments", fromlist=["AttachmentLimits"]
        ).AttachmentLimits(max_file_bytes=50))
        self.assertEqual((result["status"], result["error"]["code"]), ("rejected", "file_too_large"))
        self.assertTrue(_fields_empty(result))

    def test_malformed_office_files_fail_closed(self):
        broken_xlsx = io.BytesIO()
        with zipfile.ZipFile(broken_xlsx, "w") as archive:
            archive.writestr("xl/workbook.xml", "<workbook><sheets>")
        broken_docx = io.BytesIO()
        with zipfile.ZipFile(broken_docx, "w") as archive:
            archive.writestr("word/document.xml", "<w:document><w:t>Quantity 500 pcs")
        for name, data in (("broken.xlsx", broken_xlsx.getvalue()), ("broken.docx", broken_docx.getvalue())):
            result = extract_bytes(data, name)
            self.assertEqual(result["status"], "failed", name)
            self.assertEqual(result["error"]["code"], "corrupt_document", name)
            self.assertTrue(_fields_empty(result), name)

    def test_chinese_rfq_fixture_keeps_written_units(self):
        text = (
            "TEST FIXTURE\n"
            "零件名称：法兰盘\n"
            "材质：304不锈钢\n"
            "数量：500件\n"
            "数量：12公斤\n"
            "图号：FL-001\n"
        )
        collector = FieldCollector(50)
        extract_from_lines([(f"line {i}", line) for i, line in enumerate(text.splitlines(), 1)], collector)
        quantities = collector.values["quantities"]
        units = {(item["quantity"], item["unit"]) for item in quantities}
        self.assertIn((500, "pcs"), units)
        self.assertIn((12, "kg"), units)
        self.assertEqual([item["value"] for item in collector.values["materials"]], ["304不锈钢"])

    def test_parenthetical_conversion_is_not_a_second_quantity(self):
        result = extract_bytes(b"TEST FIXTURE\nQuantity: 500 lb (227 kg)\n", "TEST_FIXTURE_qty.txt")
        quantities = result["fields"]["quantities"]
        self.assertEqual([(item["quantity"], item["unit"]) for item in quantities], [(500, "lb")])

    def test_inconsistent_ok_status_does_not_fill_quote_fields(self):
        if not HAS_PYPDF:
            self.skipTest("pypdf is not installed")
        scan = extract_bytes((FIXTURES / "TEST_FIXTURE_scan.pdf").read_bytes(), "bracket_drawing.pdf")
        scan["status"] = "ok"
        scan["fields"]["materials"] = [{"value": "Q235", "location": "fixture"}]
        scan["fields"]["quantities"] = [{"value": "200 pcs", "quantity": 200, "unit": "pcs", "period": None, "location": "fixture"}]
        decision = _classify(
            "Please quote sheet metal brackets per attached drawing.",
            attachments=["bracket_drawing.pdf"],
            attachment_extractions=[scan],
        )
        provided = {item["field"] for item in decision["quote_readiness"]["provided_fields"]}
        self.assertNotIn("material", provided)
        self.assertNotIn("thickness", provided)
        self.assertIn("ATTACHMENT_NOT_FULLY_READ", decision["quote_readiness"]["reasons"])

    def test_imperial_weight_keeps_the_written_unit(self):
        result = extract_bytes(b"TEST FIXTURE\nQuantity: 500 lb\n", "TEST_FIXTURE_qty.txt")
        quantity = result["fields"]["quantities"][0]
        self.assertEqual((quantity["quantity"], quantity["unit"]), (500, "lb"))
        metric = extract_bytes("TEST FIXTURE\n数量：500公斤\n".encode(), "TEST_FIXTURE_qty_zh.txt")
        self.assertEqual(metric["fields"]["quantities"][0]["unit"], "kg")


class TestQuoteReadinessHardening(unittest.TestCase):
    def test_unread_scan_does_not_guess_drawing_details(self):
        if not HAS_PYPDF:
            self.skipTest("pypdf is not installed")
        scan = extract_bytes((FIXTURES / "TEST_FIXTURE_scan.pdf").read_bytes(), "drawing.pdf")
        decision = _classify(
            "Please quote the attached drawing.",
            attachments=["drawing.pdf"],
            attachment_extractions=[scan],
        )
        provided = {item["field"] for item in decision["quote_readiness"]["provided_fields"]}
        self.assertNotIn("tolerance", provided)
        self.assertNotIn("thickness", provided)
        self.assertIn("ATTACHMENT_NOT_FULLY_READ", decision["quote_readiness"]["reasons"])
        self.assertNotEqual(decision["quote_readiness"]["status"], "ready")

    def test_thickness_in_an_attachment_counts_in_either_unit_system(self):
        for line in ("Thickness: 2 mm", "Thickness: 0.125 inch", "厚度：3毫米", "厚度：0.08英寸"):
            text = (
                "TEST FIXTURE\nSheet metal bracket\nMaterial: Q235\n"
                f"{line}\nQuantity: 200 pcs\nDrawing: BR-1\n"
            )
            extracted = extract_bytes(text.encode(), "TEST_FIXTURE_sheet.txt")
            self.assertTrue(extracted["quote_hints"]["thickness"], line)
            decision = _classify(
                "Please quote the attached sheet metal parts.",
                attachments=["TEST_FIXTURE_sheet.txt"],
                attachment_extractions=[extracted],
            )
            required = [item["field"] for item in decision["missing_fields"] if item["importance"] == "required"]
            self.assertNotIn("thickness", required, line)

    def test_bare_millimetres_are_not_read_as_thickness(self):
        decision = _classify(
            "Please quote 200 pcs sheet metal brackets, material Q235, drawing BR-1, length 120 mm."
        )
        required = [item["field"] for item in decision["missing_fields"] if item["importance"] == "required"]
        self.assertIn("thickness", required)

    def test_tooling_in_an_attachment_counts_for_injection_molding(self):
        text = (
            "TEST FIXTURE\nInjection molded cover\nMaterial: PA66\n"
            "Quantity: 2000 pcs\nDrawing: CV-1\nTooling: buyer supplies the mold\n"
        )
        extracted = extract_bytes(text.encode(), "TEST_FIXTURE_mold.txt")
        decision = _classify(
            "Please quote the attached injection molded parts.",
            attachments=["TEST_FIXTURE_mold.txt"],
            attachment_extractions=[extracted],
        )
        required = [item["field"] for item in decision["missing_fields"] if item["importance"] == "required"]
        self.assertNotIn("tooling", required)

    def test_required_fields_for_the_named_categories(self):
        expected = {
            "cnc_machined_parts": {"drawing", "material", "quantity"},
            "injection_molding": {"drawing", "material", "quantity", "tooling"},
            "sheet_metal": {"drawing", "material", "thickness", "quantity"},
            "heavy_machinery": {"product", "specification", "quantity", "destination"},
            "construction_machinery": {"product", "specification", "quantity", "destination"},
            "engineering_vehicles": {"product", "specification", "quantity", "destination"},
            "mechanical_equipment": {"product", "specification", "quantity"},
            "transportation_equipment": {"product", "specification", "quantity", "destination"},
            "spare_parts": {"product", "quantity"},
        }
        for name, fields in expected.items():
            required = set()
            for item in RULES[name].required:
                required.update((item,) if isinstance(item, str) else item)
            self.assertTrue(fields <= required, name)
        spare = RULES["spare_parts"].required
        self.assertIn(("part_number", "machine_model"), spare)


if __name__ == "__main__":
    unittest.main()
