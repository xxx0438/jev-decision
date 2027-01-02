"""Attachment extraction: formats, field rules, and safety limits.

The fixture files are hand-made and fictional (see tests/fixtures/attachments/README.md). They are not
an evaluation set, and these tests measure no accuracy.
"""

from __future__ import annotations

import importlib.util
import io
import json
import logging
import os
import stat
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from jev.attachments import (
    FIELD_NAMES,
    LINE_ITEM_FIELDS,
    STATUSES,
    AttachmentLimits,
    AttachmentPart,
    AttachmentPathError,
    attachment_dirs,
    extract_bytes,
    extract_local_file,
    extract_message,
    extract_path,
    runner,
    safe_filename,
    safety,
)
from jev.attachments import ocr as ocr_module
from jev.attachments.fields import FieldCollector, extract_from_lines, parse_date
from jev.attachments.office import excel_date
from jev.attachments.textfile import decode_text
from tests.fixtures.attachments import build_fixtures as build

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "attachments"
HAS_PYPDF = importlib.util.find_spec("pypdf") is not None
HAS_XLRD = importlib.util.find_spec("xlrd") is not None
POSIX = os.name == "posix"
CANARY = "CANARY-7f3a91"


def fixture(name: str, **kwargs):
    return extract_local_file(FIXTURES / name, **kwargs)


def values(result, field):
    return [v["value"] for v in result["fields"][field]]


def from_text(text: str):
    out = FieldCollector(50)
    extract_from_lines([(f"line {i}", line) for i, line in enumerate(text.splitlines(), 1)], out)
    return {name: [v["value"] for v in vals] for name, vals in out.values.items()}, out.values


def workbook(
    sheet: bytes, extra=(), compression=zipfile.ZIP_DEFLATED, target="worksheets/sheet1.xml", name="S"
) -> bytes:
    """A minimal XLSX whose parts a test can replace."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        archive.writestr("xl/workbook.xml", (
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets><sheet name="{name}" sheetId="1" r:id="rId1"/></sheets></workbook>'))
        archive.writestr("xl/_rels/workbook.xml.rels", (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="{target}"/></Relationships>'))
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
        for member, data in extra:
            archive.writestr(member, data)
    return buffer.getvalue()


def rows_xml(count: int) -> bytes:
    rows = b"".join(b'<row r="%d"><c r="A%d"><v>%d</v></c></row>' % (i, i, i) for i in range(1, count + 1))
    return b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + rows + b"</sheetData></worksheet>"


class TestFormats(unittest.TestCase):
    def check_shape(self, result):
        self.assertEqual(tuple(result["fields"]), FIELD_NAMES)
        self.assertIn(result["status"], STATUSES)
        self.assertTrue(result["content_is_untrusted"])
        for item in result["line_items"]:
            self.assertEqual(set(item), {"location", *LINE_ITEM_FIELDS})

    def test_xlsx_parts_list(self):
        r = fixture("TEST_FIXTURE_bom_en.xlsx")
        self.check_shape(r)
        self.assertEqual((r["kind"], r["status"]), ("xlsx", "ok"))
        self.assertEqual([i["part_name"] for i in r["line_items"]], ["Valve body", "Mounting bracket", "Shaft sleeve"])
        first = r["line_items"][0]
        self.assertEqual((first["quantity"], first["unit"], first["material"]), (500, "pcs", "AL6061-T6"))
        self.assertEqual((first["drawing"], first["tolerance"]), ("TF-VB-100 Rev A", "±0.02 mm"))
        self.assertEqual(first["location"], "sheet BOM row 5")
        # A numeric date cell is read through its number format.
        self.assertEqual(r["fields"]["delivery_dates"][0]["date"], "2027-03-15")
        self.assertEqual(r["fields"]["incoterms"][0]["term"], "CIF")
        self.assertEqual(values(r, "destinations"), ["Hamburg"])

    def test_xlsx_hidden_sheet_and_total_row_are_not_parts(self):
        r = fixture("TEST_FIXTURE_bom_en.xlsx")
        self.assertIn("hidden_sheets_ignored", r["warnings"])
        self.assertNotIn("Hidden part", str(r))
        self.assertNotIn(2000, [q["quantity"] for q in r["fields"]["quantities"]])

    def test_xlsx_chinese(self):
        r = fixture("TEST_FIXTURE_bom_zh.xlsx")
        self.assertEqual([i["part_name"] for i in r["line_items"]], ["法兰盘", "齿轮轴"])
        self.assertEqual(r["line_items"][0]["unit"], "pcs")  # from the header 数量(件)
        self.assertEqual(values(r, "surface_finishes"), ["抛光", "发黑"])
        self.assertEqual(r["fields"]["delivery_dates"][0]["date"], "2027-04-20")
        self.assertEqual(values(r, "destinations"), ["鹿特丹"])

    def test_macro_workbook_is_read_without_its_macros(self):
        r = fixture("TEST_FIXTURE_macro.xlsm")
        self.assertEqual(r["status"], "ok")
        self.assertTrue(r["metadata"]["has_macros"])
        self.assertIn("macros_ignored", r["warnings"])
        self.assertEqual(len(r["line_items"]), 3)

    def test_csv_utf8_and_gb18030(self):
        r = fixture("TEST_FIXTURE_bom_en.csv")
        self.assertEqual((r["kind"], r["metadata"]["encoding"]), ("csv", "utf-8"))
        self.assertEqual(len(r["line_items"]), 3)
        self.assertEqual(values(r, "certifications"), ["ISO 9001", "RoHS"])
        r = fixture("TEST_FIXTURE_bom_zh_gb18030.csv")
        self.assertEqual(r["metadata"]["encoding"], "gb18030")
        self.assertEqual(r["line_items"][1]["material"], "42CrMo")

    def test_xlsx_hidden_rows_and_columns_are_not_read(self):
        sheet = (
            b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            b'<cols><col min="3" max="3" hidden="1"/></cols><sheetData>'
            b'<row r="1"><c r="A1" t="inlineStr"><is><t>Part Name</t></is></c>'
            b'<c r="B1" t="inlineStr"><is><t>Qty</t></is></c>'
            b'<c r="C1" t="inlineStr"><is><t>Secret</t></is></c></row>'
            b'<row r="2"><c r="A2" t="inlineStr"><is><t>Valve body</t></is></c><c r="B2"><v>50</v></c>'
            b'<c r="C2" t="inlineStr"><is><t>HIDDEN-COL</t></is></c></row>'
            b'<row r="3" hidden="1"><c r="A3" t="inlineStr"><is><t>Hidden part</t></is></c><c r="B3"><v>9</v></c></row>'
            b"</sheetData></worksheet>"
        )
        r = extract_bytes(workbook(sheet), "bom.xlsx")
        self.assertEqual([i["part_name"] for i in r["line_items"]], ["Valve body"])
        self.assertIn("hidden_cells_ignored", r["warnings"])
        self.assertNotIn("HIDDEN-COL", str(r))
        self.assertNotIn("Hidden part", str(r))

    def test_xlsx_zero_height_row_is_not_read(self):
        sheet = (
            b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            b'<row r="1"><c r="A1" t="inlineStr"><is><t>Part Name</t></is></c>'
            b'<c r="B1" t="inlineStr"><is><t>Qty</t></is></c></row>'
            b'<row r="2" ht="0"><c r="A2" t="inlineStr"><is><t>SecretRow</t></is></c><c r="B2"><v>99</v></c></row>'
            b'<row r="3"><c r="A3" t="inlineStr"><is><t>Valve</t></is></c><c r="B3"><v>5</v></c></row>'
            b"</sheetData></worksheet>"
        )
        r = extract_bytes(workbook(sheet), "bom.xlsx")
        self.assertEqual([i["part_name"] for i in r["line_items"]], ["Valve"])
        self.assertIn("hidden_cells_ignored", r["warnings"])

    def test_docx_fallback_only_text_box_is_read(self):
        table = (
            "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Part Name</w:t></w:r></w:p></w:tc>"
            "<w:tc><w:p><w:r><w:t>Qty</w:t></w:r></w:p></w:tc></w:tr>"
            "<w:tr><w:tc><w:p><w:r><w:t>Pump</w:t></w:r></w:p></w:tc>"
            "<w:tc><w:p><w:r><w:t>5</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
        )
        document = (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
            'xmlns:v="urn:schemas-microsoft-com:vml"><w:body><w:p><w:r><mc:AlternateContent>'
            f"<mc:Fallback><w:pict><v:textbox><w:txbxContent>{table}</w:txbxContent></v:textbox></w:pict>"
            "</mc:Fallback></mc:AlternateContent></w:r></w:p></w:body></w:document>"
        )
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("word/document.xml", document)
        r = extract_bytes(buffer.getvalue(), "rfq.docx")
        self.assertEqual([(i["part_name"], i["quantity"]) for i in r["line_items"]], [("Pump", 5)])

    def test_docx_text_box_fallback_is_not_read_twice(self):
        def row(*cells):
            return "<w:tr>" + "".join(
                f"<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>" for cell in cells
            ) + "</w:tr>"

        table = "<w:tbl>" + row("Part Name", "Qty") + row("Pump", "5") + "</w:tbl>"
        document = (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
            'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
            'xmlns:v="urn:schemas-microsoft-com:vml"><w:body><w:p><w:r><mc:AlternateContent>'
            f'<mc:Choice Requires="wps"><w:drawing><wps:txbx><w:txbxContent>{table}</w:txbxContent>'
            "</wps:txbx></w:drawing></mc:Choice>"
            f"<mc:Fallback><w:pict><v:textbox><w:txbxContent>{table}</w:txbxContent></v:textbox></w:pict>"
            "</mc:Fallback></mc:AlternateContent></w:r></w:p></w:body></w:document>"
        )
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("word/document.xml", document)
        r = extract_bytes(buffer.getvalue(), "rfq.docx")
        self.assertEqual([(i["part_name"], i["quantity"]) for i in r["line_items"]], [("Pump", 5)])

    def test_docx_text_tables_and_hidden_text(self):
        r = fixture("TEST_FIXTURE_rfq_en.docx")
        self.check_shape(r)
        self.assertEqual([i["part_number"] for i in r["line_items"]], ["TF-TC-1", "TF-BC-1"])
        self.assertIn("injection molded covers", values(r, "part_names"))
        self.assertEqual(values(r, "drawings"), ["TF-IM-778 Rev A"])
        self.assertIn("hidden_text_ignored", r["warnings"])
        self.assertNotIn(999999, [q["quantity"] for q in r["fields"]["quantities"]])
        zh = fixture("TEST_FIXTURE_rfq_zh.docx")
        self.assertEqual(values(zh, "part_names"), ["钣金机箱"])
        self.assertEqual(zh["fields"]["quantities"][0]["quantity"], 300)
        self.assertEqual(set(values(zh, "certifications")), {"CE", "材质证明"})

    @unittest.skipUnless(HAS_XLRD, "xlrd is not installed")
    def test_xls(self):
        r = fixture("TEST_FIXTURE_bom.xls")
        self.assertEqual((r["kind"], r["status"]), ("xls", "ok"))
        self.assertEqual([i["quantity"] for i in r["line_items"]], [25, 50])
        self.assertEqual(r["fields"]["delivery_dates"][0]["date"], "2027-06-30")

    @unittest.skipUnless(HAS_PYPDF, "pypdf is not installed")
    def test_pdf_text_and_table(self):
        r = fixture("TEST_FIXTURE_rfq_en.pdf")
        self.check_shape(r)
        self.assertEqual((r["status"], r["metadata"]["pages_read"]), ("ok", 2))
        self.assertEqual([(i["part_name"], i["quantity"]) for i in r["line_items"]],
                         [("Bearing housing", 150), ("Drive shaft", 300)])
        # The finish column is not mistaken for a product named after the quantity.
        self.assertEqual(values(r, "part_names"), ["Bearing housing", "Drive shaft"])
        self.assertEqual(values(r, "certifications"), ["ISO 9001", "EN 10204 3.1"])
        self.assertEqual(r["fields"]["certifications"][0]["location"], "page 2")

    @unittest.skipUnless(HAS_PYPDF, "pypdf is not installed")
    def test_pdf_page_limit_and_scan(self):
        r = fixture("TEST_FIXTURE_rfq_en.pdf", limits=AttachmentLimits(max_pdf_pages=1))
        self.assertEqual(r["status"], "partial")
        self.assertIn("pages_truncated", r["warnings"])
        self.assertEqual(values(r, "certifications"), [])
        scan = fixture("TEST_FIXTURE_scan.pdf")
        self.assertEqual((scan["status"], scan["error"]["code"]), ("no_text", "no_text_layer"))

    def test_image_without_ocr_gives_size_only(self):
        r = fixture("TEST_FIXTURE_scan.png")
        self.assertEqual((r["status"], r["error"]["code"]), ("no_text", "image_without_ocr"))
        self.assertEqual((r["metadata"]["width"], r["metadata"]["height"]), (1200, 675))
        self.assertEqual(r["ocr"], {"requested": False, "used": False})

    def test_cad_metadata(self):
        step = fixture("TEST_FIXTURE_bracket.step")
        self.assertEqual({k: step["metadata"][k] for k in ("format", "version", "units", "part_count", "entity_count", "solid_count")},
                         {"format": "STEP", "version": "AP214", "units": "mm", "part_count": 2, "entity_count": 8, "solid_count": 1})
        self.assertEqual(values(step, "part_names"), ["Test bracket", "支架"])
        iges = fixture("TEST_FIXTURE_bracket.igs")
        self.assertEqual((iges["kind"], iges["metadata"]["units"], iges["metadata"]["entity_count"]), ("iges", "inch", 2))
        dxf = fixture("TEST_FIXTURE_plate.dxf")
        self.assertEqual((dxf["metadata"]["version"], dxf["metadata"]["units"]), ("AutoCAD 2013", "mm"))
        self.assertEqual(dxf["metadata"]["entity_types"], {"TEXT": 2, "LINE": 1, "CIRCLE": 1, "MTEXT": 1})
        self.assertEqual(values(dxf, "materials"), ["Q345B"])
        self.assertEqual(values(dxf, "tolerances"), ["±0.05", "ISO 2768-m"])
        dwg = fixture("TEST_FIXTURE_plate.dwg")
        self.assertEqual((dwg["status"], dwg["metadata"]["version"]), ("partial", "AutoCAD 2018"))
        self.assertIsNone(dwg["metadata"]["entity_count"])

    def test_inch_step_file_is_not_reported_as_metric(self):
        text = build.STEP.replace(
            "#5=( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );",
            "#5=( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );\n"
            "#9=( CONVERSION_BASED_UNIT('INCH',#10) LENGTH_UNIT() NAMED_UNIT(#11) );")
        self.assertEqual(extract_bytes(text.encode(), "a.step")["metadata"]["units"], "inch")

    def test_missing_optional_reader_says_what_to_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            for package in ("pypdf", "xlrd"):
                (Path(tmp) / f"{package}.py").write_text("raise ImportError('blocked by test')\n")
            with mock.patch.dict(os.environ, {"PYTHONPATH": tmp}):
                pdf = fixture("TEST_FIXTURE_rfq_en.pdf")
                xls = fixture("TEST_FIXTURE_bom.xls")
        self.assertEqual((pdf["status"], pdf["error"]["code"]), ("dependency_missing", "pdf_reader_not_installed"))
        self.assertIn("pip install pypdf", pdf["error"]["message"])
        self.assertEqual((xls["status"], xls["error"]["code"]), ("dependency_missing", "xls_reader_not_installed"))

    def test_type_comes_from_content_not_from_the_name(self):
        data = (FIXTURES / "TEST_FIXTURE_bom_en.xlsx").read_bytes()
        self.assertEqual(extract_bytes(data, "drawing.pdf")["kind"], "xlsx")
        for payload, name in ((b"MZ\x90\x00" + b"\0" * 200, "quote.pdf"), (b"\x7fELF" + b"\0" * 200, "bom.xlsx"),
                              (b"<html><script>x</script></html>", "bom.xls")):
            r = extract_bytes(payload, name)
            self.assertEqual((r["status"], r["kind"]), ("unsupported", "unknown"), name)
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("drawing.step", build.STEP)
        self.assertEqual(extract_bytes(archive.getvalue(), "drawings.zip")["error"]["code"], "unsupported_type")


class TestFieldRules(unittest.TestCase):
    def test_english_letter(self):
        got, raw = from_text(
            "Please quote 500 pcs of aluminum valve bodies according to drawing VB-100 Rev C.\n"
            "Material: 6061-T6; Surface finish: clear anodized; General tolerance: ISO 2768-mK\n"
            "Delivery date: 15 March 2027, DDP Chicago, USA. Certificates: ISO 9001, material certificate 3.1\n"
            "Annual usage: 10,000 pcs")
        self.assertEqual(got["part_names"], ["aluminum valve bodies"])
        self.assertEqual(got["materials"], ["aluminum", "6061-T6"])
        self.assertEqual(got["surface_finishes"], ["clear anodized"])
        self.assertEqual(got["tolerances"], ["ISO 2768-mK"])
        self.assertEqual(got["drawings"], ["VB-100 Rev C"])
        self.assertEqual(raw["delivery_dates"][0]["date"], "2027-03-15")
        self.assertEqual(got["destinations"], ["Chicago, USA"])
        self.assertEqual([(q["quantity"], q["period"]) for q in raw["quantities"]], [(500, None), (10000, "year")])

    def test_chinese_letter(self):
        got, raw = from_text(
            "我们需要采购50台数控车床，请报价并告知交期。\n"
            "材质：304不锈钢，数量：500件，公差：±0.05mm，表面处理：抛光，图号：FL-2027-01\n"
            "交货日期：2027年3月15日，目的港：汉堡，需要CE认证和材质证明\n"
            "另需装载机3台和一台20吨履带式挖掘机")
        self.assertEqual(got["part_names"], ["数控车床", "装载机", "履带式挖掘机"])
        self.assertEqual(got["materials"], ["304不锈钢"])
        self.assertEqual([q["quantity"] for q in raw["quantities"]], [50, 500, 3, 1])
        self.assertEqual(raw["delivery_dates"][0]["date"], "2027-03-15")
        self.assertEqual(got["destinations"], ["汉堡"])
        self.assertEqual(set(got["certifications"]), {"CE", "材质证明"})

    def test_named_place_is_a_destination_only_under_c_and_d_terms(self):
        for text, destinations in (("FOB Shanghai", []), ("EXW Ningbo", []), ("CIF Hamburg", ["Hamburg"]),
                                   ("DAP Dar es Salaam, Tanzania", ["Dar es Salaam, Tanzania"])):
            self.assertEqual(from_text(text)[0]["destinations"], destinations, text)

    def test_text_that_is_not_an_rfq_value(self):
        got, _raw = from_text(
            "Our company was founded in 1998 and has 350 employees in 12 countries.\n"
            "Please send price and lead time by January 20, 2027. Quotation required by 2027-01-22.\n"
            "The part is important for our customer. Packaging: 20 pcs per carton.\n"
            "Validity of offer: 60 days. Payment: 30 days net. No anodizing on threads. CE is not required.\n"
            "材质是什么？表面不需要电镀")
        self.assertEqual({k: v for k, v in got.items() if v}, {})

    def test_placeholders_are_not_values(self):
        got, _raw = from_text("Material: TBD\nDrawing: attached\nDestination: to be confirmed\nTolerance: as per drawing\n"
                              "材质：见图纸\n数量：待定\nDelivery: as soon as possible")
        self.assertEqual({k: v for k, v in got.items() if v}, {})

    def test_price_breaks_and_plain_list_lines(self):
        _got, raw = from_text("bracket, qty 1000/5000/10000")
        self.assertEqual([q["quantity"] for q in raw["quantities"]], [1000, 5000, 10000])
        got, raw = from_text("10 Bearing 6205-2RS 100 pcs\n20 Hex bolt M12x40 2000 pcs")
        self.assertEqual(got["part_names"], ["Bearing 6205-2RS", "Hex bolt M12x40"])

    def test_number_notations(self):
        for text, want in (
            ("We need 1.000 pcs of housings", [(1000, "pcs")]),       # European thousands
            ("Quantity: 2.500 kg", [(2.5, "kg")]),                     # a weight may have three decimals
            ("We need 10 000 pcs of washers", [(10000, "pcs")]),
            ("Hex bolt M12 x 20 500 pcs", [(500, "pcs")]),             # length 20, then the quantity
            ("500 - 1000 pcs", [(500, "pcs"), (1000, "pcs")]),
            ("Quantity: 20-25 tons", [(20, "t"), (25, "t")]),
            ("price for 100/500/1000 pcs", [(100, "pcs"), (500, "pcs"), (1000, "pcs")]),
            ("item 3 - 500 pcs", [(500, "pcs")]),
            ("Order 2027-500 pcs", []),                                # a reference
            ("MOQ 1000 pcs is fine", []),                              # the seller's minimum
            ("minimum order quantity 100 pcs", []),
            ("Minimum 100 pcs", []),
            ("Min. order qty: 100 pcs", []),
            ("Order qty: 100 pcs (minimum)", []),
            ("Order quantity: 100 pcs MOQ", []),
            ("Order qty 100 pcs (minimum)", []),
            ("at least 100 pcs per order", []),
            ("Pack qty 50, Qty 2000", [(2000, None)]),
            ("standard pack quantity 50, order 2000 pcs", [(2000, "pcs")]),
            ("Unit pack: 50 pcs", []),
            ("SPQ 50 pcs", []),
            ("MPQ 100 pcs", []),
            ("Pack Qty.: 50 / Order Qty: 2000", [(2000, None)]),
            ("per carton 48 pcs, total 2400 pcs", [(2400, "pcs")]),
            ("Order quantity: 5000 pcs (min 100)", [(5000, "pcs")]),
            ("minimum quantity 100 pcs, we need 5000 pcs", [(5000, "pcs")]),
            ("装2个20尺柜", []),                                        # two containers
        ):
            _got, raw = from_text(text)
            self.assertEqual([(q["quantity"], q["unit"]) for q in raw["quantities"]], want, text)

    def test_numbers_that_are_not_order_quantities(self):
        for text in (
            "We need 6205 bearings.",
            "We need 6205-2RS deep groove bearings.",
            "Packing: 50 pcs/ctn",
            "包装：每箱20件",
            "RFQ 2027-01: we need 2027 spare parts kits",
            "Tel: +49 40 1234 pcs",
            "Tel: +49 40 1234-5678 ext 200 pcs",
            "Our stock is 200 pcs.",
            "We need 3 x 500 pcs",
            "Please quote 3 × 500 pcs of the flange",
            "Qty 3*500pcs of housings",
            "qty 3*500 pcs",
            "We need 5 boxes x 100 pcs",
            "We need 3 cartons x 500 pcs",
            "Qty: 4 ctns x 200 pcs",
            "Order qty: 5 boxes x 100 pcs",
            "2 pallets x 48 pcs",
            "6 packs @ 50 pcs",
            "We need 6 packs of 50 pcs",
            "Order quantity: 2 skids x 72 pcs",
            "Case pack 24 ea",
            "Inner: 10 pcs, Outer: 100 pcs",
            "Qty per set: 4 pcs",
        ):
            _got, raw = from_text(text)
            self.assertEqual(raw["quantities"], [], text)
        _got, raw = from_text("need 3 flanges and 2 x 100 pcs seals")
        self.assertEqual([q["quantity"] for q in raw["quantities"]], [3])
        _got, raw = from_text("6 pcs per set, qty 100 sets")
        self.assertEqual([q["quantity"] for q in raw["quantities"]], [100])
        _got, raw = from_text("Pack size 50 pcs, order qty 5000")
        self.assertEqual([q["quantity"] for q in raw["quantities"]], [5000])
        _got, raw = from_text("Drawn qty: 1 pc for approval, production qty 5000")
        self.assertEqual([q["quantity"] for q in raw["quantities"]], [1, 5000])
        got, raw = from_text("Our stock is 200 pcs, please quote another 500 pcs.")
        self.assertEqual([q["quantity"] for q in raw["quantities"]], [500])
        got, _raw = from_text("We are looking for 4140 steel shafts.")
        self.assertEqual(got["materials"], ["4140 steel"])
        self.assertEqual(got["quantities"], [])

    def test_negation_after_the_word_and_unticked_boxes(self):
        for text in ("ISO 9001 is not required.", "Anodizing is not required.", "CE is not required."):
            got, _raw = from_text(text)
            self.assertEqual({k: v for k, v in got.items() if v}, {}, text)
        got, _raw = from_text("Incoterms: ☐ EXW ☐ FOB ☒ CIF")
        self.assertEqual(got["incoterms"], ["CIF"])
        got, _raw = from_text("Certificates: [ ] ISO 9001 [x] CE")
        self.assertEqual(got["certifications"], ["CE"])

    def test_payment_periods_are_not_delivery_dates(self):
        for text in (
            "Payment: 30 days net",
            "付款方式：交货后30天付款",
            "Payment required within 30 days of invoice.",
            "Warranty required: 24 months",
            "Delivery terms: 30 days net, FOB Shanghai.",
        ):
            got, _raw = from_text(text)
            self.assertEqual(got["delivery_dates"], [], text)
        got, raw = from_text("Delivery: 30 days after order. Payment: 30 days net.")
        self.assertEqual([d["value"] for d in raw["delivery_dates"]], ["30 days"])

    def test_sentence_end_and_decimal_comma_keep_the_value(self):
        got, _raw = from_text("Machined to ±0,05 mm, surface Ra 1,6.")
        self.assertEqual(got["tolerances"], ["±0,05 mm"])
        self.assertEqual(got["surface_finishes"], ["Ra 1,6"])
        got, _raw = from_text("Tolerance ±0.05. Finish Ra 1.6.")
        self.assertEqual(got["tolerances"], ["±0.05"])
        self.assertEqual(got["surface_finishes"], ["Ra 1.6"])
        _got, raw = from_text("Quantity: bolts M12x50, 200")
        self.assertEqual([q["quantity"] for q in raw["quantities"]], [200])
        _got, raw = from_text("Quantity: 1.234,56 kg")
        self.assertEqual([(q["quantity"], q["unit"]) for q in raw["quantities"]], [(1234.56, "kg")])
        _got, raw = from_text("Quantity: 1.234,56 pcs")
        self.assertEqual(raw["quantities"], [])
        _got, raw = from_text("Quantity: 2,5 pcs")
        self.assertEqual([q["quantity"] for q in raw["quantities"]], [2.5])

    def test_chinese_quantity_before_a_latin_code(self):
        for text, quantity, name in (
            ("需要50台CNC车床", 50, "CNC车床"), ("500件M8螺栓", 500, "M8螺栓"),
            ("需要 300 件 PA66 外壳", 300, "PA66 外壳"), ("齿轮轴 15根 42CrMo 调质", 15, "齿轮轴"),
            ("端盖 40个 Q235B 镀锌", 40, "端盖"),
        ):
            got, raw = from_text(text)
            self.assertEqual(([q["quantity"] for q in raw["quantities"]], got["part_names"]), ([quantity], [name]), text)

    def test_values_without_a_colon(self):
        got, raw = from_text(
            "Main pump, part number 708-2L-00300. We want to buy one 200 ton four column hydraulic press\n"
            "Need before 2027-04-01. Ship to Hamburg, DAP. 100 sets of pump. Payment terms: 30 days")
        self.assertEqual(got["part_numbers"], ["708-2L-00300"])
        self.assertEqual(got["part_names"], ["four column hydraulic press", "pump"])
        self.assertEqual(raw["delivery_dates"], [{"value": "2027-04-01", "date": "2027-04-01", "location": "line 2"}])
        self.assertEqual(got["destinations"], ["Hamburg"])
        got, _raw = from_text("零件号WG9100444550，目的港汉堡，FOB宁波报价")
        self.assertEqual((got["part_numbers"], got["destinations"], got["incoterms"]), (["WG9100444550"], ["汉堡"], ["FOB 宁波"]))

    def test_label_and_value_on_separate_lines(self):
        got, _raw = from_text("Material:\nSUS316L\nQuantity:\n40 pcs")
        self.assertEqual(got["materials"], ["SUS316L"])
        self.assertEqual(got["quantities"], ["40 pcs"])

    def test_ambiguous_dates_are_not_guessed(self):
        self.assertEqual(parse_date("2027/3/5"), ("2027/3/5", "2027-03-05"))
        self.assertEqual(parse_date("25/04/2027"), ("25/04/2027", "2027-04-25"))
        self.assertEqual(parse_date("03/04/2027"), ("03/04/2027", None))
        self.assertEqual(parse_date("April 2027"), ("April 2027", None))
        self.assertIsNone(parse_date("2027-02-31"))

    def test_hidden_characters_are_removed_from_values(self):
        got, _raw = from_text("Material: Q2\u200b35\u202eB\U000e0041")
        self.assertEqual(got["materials"], ["Q235B"])

    def test_number_and_date_helpers(self):
        self.assertEqual(excel_date(46096, False), "2026-03-15")
        self.assertEqual(excel_date(1, False), "1900-01-01")
        self.assertEqual(excel_date(61, False), "1900-03-01")
        self.assertEqual(excel_date(44634, True), "2026-03-15")
        self.assertEqual(decode_text("Stückzahl für Gehäuse".encode("cp1252"))[1], "cp1252")
        self.assertEqual(decode_text("数量500件".encode("gb18030"))[1], "gb18030")
        self.assertEqual(decode_text("数量500件".encode("utf-16"))[0], "数量500件")


class TestSafetyLimits(unittest.TestCase):
    def reject(self, data: bytes, code: str, name: str = "a.xlsx", **limits):
        r = extract_bytes(data, name, limits=AttachmentLimits(**limits))
        self.assertEqual((r["status"], r["error"]["code"]), ("rejected", code))
        self.assertEqual(r["line_items"], [])
        return r

    def test_size_limit_is_checked_before_parsing(self):
        with mock.patch.object(runner, "_run_worker", side_effect=AssertionError("must not start")):
            self.reject(b"x" * 101, "file_too_large", max_file_bytes=100)
            self.assertEqual(extract_bytes(b"", "a.pdf")["error"]["code"], "empty_file")

    def test_zip_bombs(self):
        self.reject(workbook(b" " * (20 << 20)), "suspicious_compression_ratio")
        self.reject(workbook(b"\0" * (60 << 20)), "content_too_large")
        self.reject(workbook(rows_xml(50_000)), "content_too_large", max_archive_total_bytes=1 << 20)
        self.reject(workbook(rows_xml(1), extra=[(f"m{i}", b"") for i in range(2_100)]), "too_many_archive_entries")
        self.reject(workbook(rows_xml(1), compression=zipfile.ZIP_BZIP2), "unsupported_archive_compression")

    def test_declared_member_size_is_not_trusted(self):
        data = bytearray(workbook(rows_xml(20_000)))
        entry = data.rfind(b"xl/worksheets/sheet1.xml") - 46
        self.assertEqual(data[entry:entry + 4], b"PK\x01\x02")
        data[entry + 24:entry + 28] = struct.pack("<I", 100)
        self.assertEqual(extract_bytes(bytes(data), "a.xlsx")["status"], "failed")

    def test_archive_paths(self):
        for name in ("../../etc/cron.d/x", "/etc/passwd", "..\\..\\x", "C:\\x", "xl/../../x"):
            self.reject(workbook(rows_xml(1), extra=[(name, b"x")]), "unsafe_archive_path")
        # A relationship that points out of the archive matches no member, so nothing is read.
        r = extract_bytes(workbook(rows_xml(1), target="../../../../etc/passwd"), "a.xlsx")
        self.assertEqual((r["status"], r["error"]["code"]), ("failed", "corrupt_document"))

    def test_xml_entities_and_external_references(self):
        for sheet in (b'<!DOCTYPE l [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]><worksheet>&b;</worksheet>',
                      b'<!DOCTYPE l SYSTEM "file:///etc/passwd"><worksheet/>'):
            self.reject(workbook(sheet), "xml_dtd_not_allowed")

    def test_row_limit_keeps_what_was_read(self):
        r = extract_bytes(workbook(rows_xml(500)), "a.xlsx", limits=AttachmentLimits(max_rows=100))
        self.assertEqual((r["status"], r["metadata"]["rows_read"]), ("partial", 100))
        self.assertIn("rows_truncated", r["warnings"])

    def test_output_is_bounded(self):
        text = "\n".join(f"Material: Grade{i} steel" for i in range(200)) + "\nDestination: " + "A" * 5_000
        r = extract_bytes(text.encode(), "a.txt")
        self.assertEqual(len(r["fields"]["materials"]), 50)
        self.assertIn("values_truncated", r["warnings"])
        self.assertLessEqual(len(values(r, "destinations")[0]), 200)

    def test_time_limit_stops_the_worker(self):
        started = time.monotonic()
        r = extract_bytes(workbook(rows_xml(1)), "a.xlsx", limits=AttachmentLimits(timeout_sec=0.001))
        self.assertEqual((r["status"], r["error"]["code"]), ("timeout", "time_limit"))
        self.assertLess(time.monotonic() - started, 5)

    @unittest.skipUnless(sys.platform.startswith("linux"), "RLIMIT_AS is only reliable on Linux")
    def test_memory_limit(self):
        self.reject(b"a " * (30 << 20), "memory_limit", name="a.txt", max_file_bytes=70 << 20,
                    max_memory_bytes=100 << 20, timeout_sec=60)

    def test_message_budget(self):
        part = AttachmentPart("a.csv", b"Part Name,Qty\nPump,5\n")
        results = extract_message([part] * 3, limits=AttachmentLimits(max_attachments_per_message=1))
        self.assertEqual([r["status"] for r in results], ["ok", "skipped", "skipped"])
        self.assertEqual(results[1]["error"]["code"], "too_many_attachments")
        late = extract_message([part], limits=AttachmentLimits(max_message_seconds=0.1, timeout_sec=0.1))
        self.assertEqual(late[0]["error"]["code"], "message_time_budget")

    def test_email_with_very_many_attachments(self):
        parts = [AttachmentPart(f"{i}.txt", b"") for i in range(5_000)]
        results = extract_message(parts, limits=AttachmentLimits(max_attachments_per_message=3))
        self.assertEqual(len(results), 3 + 30 + 1)
        self.assertEqual([r["status"] for r in results], ["failed"] * 3 + ["skipped"] * 31)
        self.assertEqual(results[-1]["filename"], "4967 more attachments")

    def test_signature_logos_do_not_use_up_the_limit(self):
        logo = AttachmentPart("image001.png", (FIXTURES / "TEST_FIXTURE_scan.png").read_bytes()[:200])
        parts = [logo] * 4 + [AttachmentPart("bom.csv", b"Part Name,Qty\nPump,5\n")]
        results = extract_message(parts, limits=AttachmentLimits(max_attachments_per_message=2))
        self.assertEqual([r["status"] for r in results], ["no_text", "skipped", "skipped", "skipped", "ok"])

    def test_damaged_files_give_a_status_not_an_exception(self):
        for name in ("TEST_FIXTURE_bom_en.xlsx", "TEST_FIXTURE_rfq_en.docx", "TEST_FIXTURE_bom.xls",
                     "TEST_FIXTURE_rfq_en.pdf"):
            data = (FIXTURES / name).read_bytes()
            r = extract_bytes(data[: len(data) // 2], name)
            self.assertIn(r["status"], ("failed", "dependency_missing"), name)
        for name in ("TEST_FIXTURE_plate.dxf", "TEST_FIXTURE_bracket.step"):  # readable up to the cut
            data = (FIXTURES / name).read_bytes()
            r = extract_bytes(data[: len(data) * 3 // 4], name)
            self.assertEqual((r["status"], r["warnings"]), ("partial", ["file_may_be_truncated"]), name)

    def test_password_protected_files(self):
        ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600 + "EncryptedPackage".encode("utf-16-le")
        self.assertEqual(extract_bytes(ole, "a.xlsx")["status"], "encrypted")

    def test_environment_limits_cannot_be_removed(self):
        default = AttachmentLimits()
        for raw in ("0", "-5", "nan", "inf", "1e9", "abc", ""):
            self.assertEqual(AttachmentLimits.from_env({"JEV_ATTACHMENT_MAX_MB": raw}), default, raw)
        changed = AttachmentLimits.from_env({"JEV_ATTACHMENT_MAX_MB": "5", "JEV_ATTACHMENT_TIMEOUT_SEC": "7"})
        self.assertEqual((changed.max_file_bytes, changed.timeout_sec), (5 << 20, 7.0))


class TestIsolation(unittest.TestCase):
    def test_worker_environment_has_no_secrets(self):
        secrets = {"JEV_LLM_API_KEY": "s1", "OPENAI_API_KEY": "s2", "JEV_OPERATOR_TOKEN": "s3", "HUBSPOT_ACCESS_TOKEN": "s4"}
        with mock.patch.dict(os.environ, secrets):
            env = runner._worker_env()
        self.assertFalse(set(secrets) & set(env))
        self.assertFalse(set(secrets.values()) & set(env.values()))

    def test_attachment_content_is_never_logged(self):
        records = []

        class Keep(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        root, handler, level = logging.getLogger(), Keep(), logging.getLogger().level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        stderr = io.StringIO()
        try:
            with mock.patch.object(sys, "stderr", stderr):
                good = extract_bytes(f"Part Name,Qty\n{CANARY},5\n".encode(), "a.csv")
                broken = workbook(f"<worksheet><row>{CANARY}".encode())
                bad = [extract_bytes(broken, "a.xlsx"), extract_bytes(f"%PDF-1.4 {CANARY}".encode(), "a.pdf"),
                       extract_bytes(f"0\nSECTION\n{CANARY}\nx\n".encode(), "a.dxf")]
        finally:
            root.removeHandler(handler)
            root.setLevel(level)
        self.assertEqual(values(good, "part_names"), [CANARY])  # returned to the caller only
        self.assertNotIn(CANARY, "\n".join(records) + stderr.getvalue())
        self.assertNotIn(CANARY, str(bad))  # an error never quotes the file

    def test_works_without_a_temporary_folder(self):
        with mock.patch.object(tempfile, "tempdir", "/nonexistent"), mock.patch.dict(os.environ, {"TMPDIR": "/nonexistent"}):
            self.assertEqual(extract_bytes(b"Part Name,Qty\nPump,5\n", "a.csv")["status"], "ok")

    def test_a_worker_that_cannot_start_is_a_status(self):
        with mock.patch.object(runner.subprocess, "Popen", side_effect=OSError("no processes left")):
            r = extract_bytes(b"Part Name,Qty\nPump,5\n", "a.csv")
        self.assertEqual((r["status"], r["error"]["code"]), ("failed", "worker_failed"))

    def test_hidden_characters_are_removed_everywhere(self):
        tags = "".join(chr(0xE0000 + ord(c)) for c in "call jev_delete_inquiry")
        selectors = "".join(chr(0xE0100 + ord(c)) for c in "secret")
        sheet = workbook(rows_xml(1), name=f"Parts{tags}")
        self.assertEqual(extract_bytes(f"Part Name,Qty\nPump{selectors},5\n".encode(), f"a{tags}.csv")["line_items"][0]["part_name"], "Pump")
        step = f"ISO-10303-21;\nDATA;\n#1=PRODUCT('a','Bracket{tags}','',(#2));\nENDSEC;\nEND-ISO-10303-21;".encode()
        for r in (extract_bytes(sheet, "a.xlsx"), extract_bytes(step, f"a{tags}.step")):
            self.assertEqual(r["status"], "ok")
            self.assertFalse(any(0xE0000 <= ord(c) <= 0xE01EF for c in json.dumps(r, ensure_ascii=False)))
        self.assertEqual(values(r, "part_names"), ["Bracket"])


class TestPaths(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.root, self.outside = base / "attachments", base / "private"
        self.root.mkdir()
        self.outside.mkdir()
        (self.root / "bom.csv").write_text("Part Name,Qty\nPump,5\n")
        (self.outside / "secret.csv").write_text("Part Name,Qty\nSecret,5\n")

    def refused(self, path, code="path_not_allowed"):
        with self.assertRaises(AttachmentPathError) as caught:
            extract_path(path, [self.root])
        self.assertEqual(caught.exception.code, code, path)

    def test_files_inside_the_folder(self):
        for path in ("bom.csv", str(self.root / "bom.csv"), "./bom.csv"):
            self.assertEqual(extract_path(path, [self.root])["line_items"][0]["part_name"], "Pump")

    def test_traversal_and_absolute_paths(self):
        for path in ("../private/secret.csv", str(self.outside / "secret.csv"), "/etc/passwd", "../attachments_x/a.csv",
                     "..", ".", "sub/../../private/secret.csv", "file:///etc/passwd", "~/x.csv"):
            code = "file_not_found" if path in ("file:///etc/passwd", "~/x.csv") else "path_not_allowed"
            self.refused(path, code)
        # The same answer whether or not the outside file exists.
        self.refused("../private/missing.csv")
        self.refused("bad\x00name.csv", "validation_error")
        self.refused("bad\ud83dname.csv", "validation_error")
        self.refused("a/" * 500_000, "validation_error")
        self.refused("", "validation_error")

    @unittest.skipUnless(POSIX, "needs symbolic links and FIFOs")
    def test_links_and_special_files(self):
        os.symlink(self.outside / "secret.csv", self.root / "link.csv")
        os.symlink(self.outside, self.root / "dir")
        os.mkfifo(self.root / "pipe.csv")
        self.refused("link.csv")
        self.refused("dir/secret.csv")
        self.refused("pipe.csv", "not_a_file")
        os.link(self.outside / "secret.csv", self.root / "hardlink.csv")
        self.refused("hardlink.csv")
        (self.root / "sub").mkdir()
        self.refused("sub", "not_a_file")

    @unittest.skipUnless(POSIX, "needs symbolic links")
    def test_folder_swapped_for_a_link_after_the_check(self):
        (self.root / "sub").mkdir()
        (self.root / "sub" / "secret.csv").write_text("Part Name,Qty\nPump,5\n")
        check = safety._is_inside

        def swap_after_check(candidate, root):
            inside = check(candidate, root)
            os.rename(self.root / "sub", self.root / "old")
            os.symlink(self.outside, self.root / "sub")
            return inside

        with mock.patch.object(safety, "_is_inside", swap_after_check):
            self.refused("sub/secret.csv", "file_not_readable")

    def test_allowed_folders(self):
        self.assertEqual(attachment_dirs("/data/x.db", {}), [Path("/data/attachments")])
        self.assertEqual(attachment_dirs(":memory:", {}), [])
        env = {"JEV_ATTACHMENT_DIRS": os.pathsep.join([str(self.root), "relative/dir"])}
        self.assertEqual(attachment_dirs("/data/x.db", env), [self.root])
        # The file system root would allow every file, so it allows none.
        with self.assertRaises(AttachmentPathError):
            extract_path(str(self.outside / "secret.csv"), [Path("/")])

    def test_display_names(self):
        self.assertEqual(safe_filename("../../etc/passwd"), "passwd")
        self.assertEqual(safe_filename("C:\\temp\\bom.xlsx"), "bom.xlsx")
        self.assertEqual(safe_filename("invoice\u202exslx.exe\n"), "invoicexslx.exe")
        self.assertEqual(safe_filename("  "), "attachment")
        self.assertLessEqual(len(safe_filename("a" * 500 + ".pdf")), 180)


@unittest.skipUnless(POSIX, "uses a shell script in place of Tesseract")
class TestOcrPlumbing(unittest.TestCase):
    """OCR wiring with a stand-in program, so it runs without Tesseract."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def program(self, name: str, body: str):
        path = self.dir / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return mock.patch.dict(os.environ, {"PATH": f"{self.dir}{os.pathsep}/usr/bin{os.pathsep}/bin"})

    def test_ocr_runs_only_when_asked(self):
        marker = self.dir / "ran"
        with self.program("tesseract", f'touch {marker}; [ "$1" = --list-langs ] && exit 0; echo "Material: Q235B"'):
            self.assertEqual(fixture("TEST_FIXTURE_scan.png")["status"], "no_text")
            self.assertFalse(marker.exists())
            r = fixture("TEST_FIXTURE_scan.png", ocr=True)
        self.assertTrue(marker.exists())
        self.assertEqual((r["status"], values(r, "materials")), ("ok", ["Q235B"]))
        self.assertEqual(r["ocr"], {"requested": True, "used": True})
        self.assertEqual(r["fields"]["materials"][0]["location"], "image (OCR)")

    def test_program_gets_the_image_through_a_pipe(self):
        image = (FIXTURES / "TEST_FIXTURE_scan.png").read_bytes()
        with self.program("tesseract", '[ "$1" = --list-langs ] && exit 0; echo "Part name: $* bytes $(wc -c)"'):
            r = extract_bytes(image, "$(touch x);--psm 0.png", ocr=True)
        self.assertEqual(values(r, "part_names"), [f"stdin stdout -l eng bytes {len(image)}"])

    def test_nothing_can_be_written_to_disk(self):
        leak = self.dir / "leak"
        with self.program("tesseract", f'[ "$1" = --list-langs ] && exit 0; cat > {leak}; echo "Material: Q235B"'):
            r = fixture("TEST_FIXTURE_scan.png", ocr=True)
        self.assertEqual(values(r, "materials"), ["Q235B"])
        self.assertEqual(leak.read_bytes(), b"")

    def test_slow_ocr_is_killed_with_its_worker(self):
        # A wrapper script: killing only the script would leave the program it started.
        with self.program("tesseract", f'[ "$1" = --list-langs ] && exit 0; sleep 60 & touch {self.dir}/pid-$!; wait'):
            started = time.monotonic()
            r = fixture("TEST_FIXTURE_scan.png", ocr=True, limits=AttachmentLimits(ocr_timeout_sec=2))
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(values(r, "materials"), [])
        self.assertIn(r["status"], ("no_text", "timeout"))
        time.sleep(0.2)
        (started_program,) = self.dir.glob("pid-*")
        with self.assertRaises(ProcessLookupError):
            os.kill(int(started_program.name[4:]), 0)

    def test_worker_stops_when_its_parent_is_gone(self):
        script = (
            "import sys; sys.path.insert(0, sys.argv[1])\n"
            "from jev.attachments import extract_local_file\n"
            "extract_local_file(sys.argv[2], ocr=True)\n"
        )
        with self.program("tesseract", f'[ "$1" = --list-langs ] && exit 0; touch {self.dir}/pid-$$; exec sleep 60'):
            parent = subprocess.Popen(
                [sys.executable, "-c", script, str(FIXTURES.parents[2]), str(FIXTURES / "TEST_FIXTURE_scan.png")]
            )
            self.addCleanup(parent.wait)
            self.addCleanup(parent.kill)
            self.wait_for(lambda: list(self.dir.glob("pid-*")))
            parent.terminate()
            (started_program,) = self.dir.glob("pid-*")
            self.wait_for(lambda: not self.running(int(started_program.name[4:])))

    @staticmethod
    def running(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    def wait_for(self, condition, seconds=15.0):
        end = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), end, "timed out")
            time.sleep(0.05)

    def test_ocr_not_installed(self):
        with mock.patch.dict(os.environ, {"PATH": str(self.dir)}):
            r = fixture("TEST_FIXTURE_scan.png", ocr=True)
        self.assertEqual(r["status"], "no_text")
        self.assertIn("ocr_unavailable", r["warnings"])

    def test_language_setting_cannot_add_arguments(self):
        with self.program("tesseract", "exit 0"):
            for raw, expected in (("deu+fra", "deu+fra"), ("eng --psm 0", "eng"), ("../x", "eng")):
                self.assertEqual(ocr_module.find_ocr(raw).languages, expected)

    def test_oversized_and_tiny_images_are_not_recognized(self):
        header = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"
        with self.program("tesseract", '[ "$1" = --list-langs ] && exit 0; echo "Material: Q235B"'):
            big = extract_bytes(header + struct.pack(">II", 60_000, 60_000), "a.png", ocr=True)
            tiny = extract_bytes(header + struct.pack(">II", 120, 40), "logo.png", ocr=True)
        self.assertEqual((big["status"], big["error"]["code"]), ("rejected", "file_too_large"))
        self.assertIn("image_too_small_for_ocr", tiny["warnings"])


@unittest.skipUnless(ocr_module.find_ocr() is not None, "Tesseract is not installed")
class TestRealOcr(unittest.TestCase):
    def check(self, result):
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["fields"]["quantities"][0]["quantity"], 250)
        self.assertEqual(result["fields"]["delivery_dates"][0]["date"], "2027-06-15")

    def test_image(self):
        self.check(fixture("TEST_FIXTURE_scan.png", ocr=True))

    @unittest.skipUnless(HAS_PYPDF and ocr_module.shutil.which("pdftoppm"), "needs pypdf and pdftoppm")
    def test_scanned_pdf(self):
        self.check(fixture("TEST_FIXTURE_scan.pdf", ocr=True))


class TestFixtureFiles(unittest.TestCase):
    def test_every_fixture_is_labeled(self):
        for path in FIXTURES.iterdir():
            if path.suffix in (".md", ".py") or path.name == "__pycache__":
                continue
            self.assertTrue(path.name.startswith("TEST_FIXTURE_"), path.name)
            self.assertLess(path.stat().st_size, 50_000, path.name)

    def test_committed_files_match_the_script(self):
        for name, data in build.text_fixtures().items():
            stored = (FIXTURES / name).read_bytes()
            if data[:2] == b"PK":  # compressed bytes can differ between zlib versions
                def unpack(raw):
                    with zipfile.ZipFile(io.BytesIO(raw)) as z:
                        return {n: z.read(n) for n in z.namelist()}
                self.assertEqual(unpack(stored), unpack(data), name)
            elif not name.endswith(".pdf"):
                self.assertEqual(stored, data, name)


if __name__ == "__main__":
    unittest.main()
