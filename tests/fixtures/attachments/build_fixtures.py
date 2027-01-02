"""Write the attachment test fixtures in this directory. TEST FIXTURES ONLY: all content is fictional.

    python tests/fixtures/attachments/build_fixtures.py

Needs xlwt for the .xls file and Pillow for the scan images; the other files use the standard library.
The output is committed, so the tests do not run this script.
"""

from __future__ import annotations

import io
import zipfile
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
NOTICE = "TEST FIXTURE - fictional data, not a real RFQ"
ZIP_DATE = (2027, 1, 1, 0, 0, 0)

BOM_EN = [
    ["Item", "Part Name", "Drawing No.", "Material", "Qty (pcs)", "Tolerance", "Surface Treatment"],
    [1, "Valve body", "TF-VB-100 Rev A", "AL6061-T6", 500, "±0.02 mm", "Hard anodized black"],
    [2, "Mounting bracket", "TF-MB-220", "Q235B", 1200, "ISO 2768-mK", "Powder coating RAL 9005"],
    [3, "Shaft sleeve", "TF-SS-010", "SUS304", 300, "±0.05 mm", "Passivated"],
]
BOM_ZH = [
    ["序号", "零件名称", "图号", "材质", "数量(件)", "公差要求", "表面处理"],
    [1, "法兰盘", "TF-FL-001", "304不锈钢", 500, "±0.05mm", "抛光"],
    [2, "齿轮轴", "TF-GS-002", "42CrMo", 1200, "h7", "发黑"],
]


# ---------------------------------------------------------------------------
# ZIP-based Office files
# ---------------------------------------------------------------------------


def make_zip(members: Sequence[Tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members:
            info = zipfile.ZipInfo(name, ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    return buffer.getvalue()


_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_SHEET = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'


def _rels(items: Sequence[Tuple[str, str, str]]) -> bytes:
    body = "".join(f'<Relationship Id="{i}" Type="{t}" Target="{escape(target)}"/>' for i, t, target in items)
    return f'{_XML}<Relationships xmlns="{_PKG_REL}">{body}</Relationships>'.encode()


def _column(index: int) -> str:
    return chr(ord("A") + index)


def _sheet_xml(rows: Sequence[Sequence[object]], dates: Sequence[str] = (), formulas: Optional[Dict[str, str]] = None) -> bytes:
    out = []
    for r, row in enumerate(rows, start=1):
        cells = []
        for c, value in enumerate(row):
            ref = f"{_column(c)}{r}"
            if value is None:
                continue
            if isinstance(value, (int, float)):
                style = ' s="1"' if ref in dates else ""
                formula = f"<f>{escape(formulas[ref])}</f>" if formulas and ref in formulas else ""
                cells.append(f'<c r="{ref}"{style}>{formula}<v>{value}</v></c>')
            else:
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>')
        out.append(f'<row r="{r}">{"".join(cells)}</row>')
    return f'{_XML}<worksheet xmlns="{_SHEET}"><sheetData>{"".join(out)}</sheetData></worksheet>'.encode()


def make_xlsx(
    sheets: Sequence[Tuple[str, bytes, bool]], extra: Sequence[Tuple[str, bytes]] = ()
) -> bytes:
    """``sheets`` holds (title, sheet XML, hidden)."""
    names = "".join(
        f'<sheet name="{escape(title)}" sheetId="{i}"{" state=" + chr(34) + "hidden" + chr(34) if hidden else ""} r:id="rId{i}"/>'
        for i, (title, _xml, hidden) in enumerate(sheets, start=1)
    )
    rels = [(f"rId{i}", f"{_REL}/worksheet", f"worksheets/sheet{i}.xml") for i in range(1, len(sheets) + 1)]
    rels.append(("rId90", f"{_REL}/styles", "styles.xml"))
    styles = (
        f'{_XML}<styleSheet xmlns="{_SHEET}"><numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy\\-mm\\-dd"/></numFmts>'
        '<cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="164" applyNumberFormat="1"/></cellXfs></styleSheet>'
    )
    members = [
        ("_rels/.rels", _rels([("rId1", f"{_REL}/officeDocument", "xl/workbook.xml")])),
        ("xl/workbook.xml", f'{_XML}<workbook xmlns="{_SHEET}" xmlns:r="{_REL}"><sheets>{names}</sheets></workbook>'.encode()),
        ("xl/_rels/workbook.xml.rels", _rels(rels)),
        ("xl/styles.xml", styles.encode()),
    ]
    members += [(f"xl/worksheets/sheet{i}.xml", xml) for i, (_t, xml, _h) in enumerate(sheets, start=1)]
    return make_zip([*members, *extra])


def _paragraph(text: str, hidden: str = "") -> str:
    run = f'<w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r>'
    if hidden:
        run += f'<w:r><w:rPr><w:vanish/></w:rPr><w:t xml:space="preserve">{escape(hidden)}</w:t></w:r>'
    return f"<w:p>{run}</w:p>"


def _word_table(rows: Sequence[Sequence[object]]) -> str:
    return "<w:tbl>" + "".join(
        "<w:tr>" + "".join(f"<w:tc>{_paragraph(str(v))}</w:tc>" for v in row) + "</w:tr>" for row in rows
    ) + "</w:tbl>"


def make_docx(body: str) -> bytes:
    return make_zip([
        ("_rels/.rels", _rels([("rId1", f"{_REL}/officeDocument", "word/document.xml")])),
        ("word/document.xml", f'{_XML}<w:document xmlns:w="{_WORD}"><w:body>{body}</w:body></w:document>'.encode()),
    ])


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


def make_pdf(pages: Sequence[Sequence[Tuple[int, int, str]]], image: Optional[Tuple[bytes, int, int]] = None) -> bytes:
    """A minimal PDF. Each page is a list of (x, y, text); ``image`` is grayscale (bytes, width, height)."""
    objects: List[bytes] = [b"<</Type/Catalog/Pages 2 0 R>>", b""]
    font = 3
    objects.append(b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>")
    kids = []

    def stream(data: bytes, extra: bytes = b"") -> bytes:
        packed = zlib.compress(data, 9)
        return b"<</Length %d/Filter/FlateDecode%s>>stream\n%s\nendstream" % (len(packed), extra, packed)

    resources = b"/Font<</F1 %d 0 R>>" % font
    if image:
        pixels, width, height = image
        objects.append(stream(pixels, b"/Type/XObject/Subtype/Image/Width %d/Height %d/ColorSpace/DeviceGray/BitsPerComponent 8" % (width, height)))
        resources += b"/XObject<</Im1 %d 0 R>>" % len(objects)
    for page in pages:
        text = b"".join(
            b"BT /F1 10 Tf %d %d Td (%s) Tj ET\n" % (
                x, y, t.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)"))
            for x, y, t in page
        )
        if image:
            text += b"q 595 0 0 335 0 480 cm /Im1 Do Q\n"
        objects.append(stream(text))
        objects.append(b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Resources<<%s>>/Contents %d 0 R>>" % (resources, len(objects)))
        kids.append(len(objects))
    objects[1] = b"<</Type/Pages/Kids[%s]/Count %d>>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids))
    out = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"
    offsets = []
    for number, content in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, content)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)


def rfq_pdf() -> bytes:
    columns = (50, 80, 190, 290, 370, 430)
    table = [
        ["No.", "Part Name", "Drawing No.", "Material", "Qty", "Surface Finish"],
        ["1", "Bearing housing", "TF-BH-201", "QT450-10", "150 pcs", "Painted RAL 5010"],
        ["2", "Drive shaft", "TF-DS-118", "42CrMo4", "300 pcs", "Black oxide"],
    ]
    first = [
        (50, 790, NOTICE), (50, 760, "REQUEST FOR QUOTATION"), (50, 740, "Delivery date: 30 April 2027"),
        (50, 725, "Terms: CIF Santos, Brazil"),
    ]
    first += [(x, 690 - 18 * r, cell) for r, row in enumerate(table) for x, cell in zip(columns, row)]
    first.append((50, 610, "General tolerance ISO 2768-mK unless otherwise stated."))
    second = [
        (50, 790, "Page 2 - terms"),
        (50, 760, "The supplier must be ISO 9001 certified and provide an EN 10204 3.1 certificate."),
    ]
    return make_pdf([first, second])


SCAN_LINES = [
    "TEST FIXTURE", "Part name: Pump cover", "Material: Aluminum 6061-T6", "Quantity: 250 pcs",
    "Delivery date: 2027-06-15",
]


def scan_images() -> Tuple[bytes, bytes]:
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("L", (1200, 675), 255)
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("DejaVuSans.ttf", 44)
    for i, line in enumerate(SCAN_LINES):
        draw.text((60, 50 + i * 115), line, fill=0, font=font)
    png = io.BytesIO()
    image.save(png, "PNG", optimize=True)
    return png.getvalue(), make_pdf([[]], (image.tobytes(), *image.size))


# ---------------------------------------------------------------------------
# CAD
# ---------------------------------------------------------------------------

STEP = f"""ISO-10303-21;
HEADER;
FILE_DESCRIPTION(('{NOTICE}'),'2;1');
FILE_NAME('TEST_FIXTURE_bracket.step','2027-01-01T00:00:00',('test fixture'),('test fixture'),'','','');
FILE_SCHEMA(('AUTOMOTIVE_DESIGN {{ 1 0 10303 214 1 1 1 1 }}'));
ENDSEC;
DATA;
#1=APPLICATION_CONTEXT('automotive design');
#2=PRODUCT_CONTEXT('',#1,'mechanical');
#3=PRODUCT('TF-100','Test bracket','',(#2));
#4=PRODUCT('TF-101','\\X2\\652F67B6\\X0\\','',(#2));
#5=( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );
#6=CARTESIAN_POINT('',(0.,0.,0.));
#7=CLOSED_SHELL('',());
#8=MANIFOLD_SOLID_BREP('',#7);
ENDSEC;
END-ISO-10303-21;
"""


def iges() -> str:
    def line(text: str, section: str, number: int) -> str:
        return f"{text:<72}{section}{number:>7}\n"

    parameters = (
        "1H,,1H;,12HTest bracket,20HTEST_FIXTURE_bracket,12HTest fixture,12HTest fixture,32,38,6,308,15,,"
        "1.,1,4HINCH,1,0.01,15H20270101.000000,0.001,100.,12HTest fixture,12HTest fixture,11,0;"
    )
    out = line(NOTICE, "S", 1)
    chunks = [parameters[i:i + 72] for i in range(0, len(parameters), 72)]
    out += "".join(line(chunk, "G", i) for i, chunk in enumerate(chunks, start=1))
    fields = ["     110       1       0       0       0       0       0       000000000",
              "     110       0       0       1       0                               0"]
    for entity in range(2):
        out += line(fields[0], "D", entity * 2 + 1) + line(fields[1], "D", entity * 2 + 2)
    for entity in range(2):
        out += f"{'110,0.,0.,0.,1.,0.,0.;':<64}{entity * 2 + 1:>8}P{entity + 1:>7}\n"
    return out + line(f"S{1:>7}G{len(chunks):>7}D{4:>7}P{2:>7}", "T", 1)


def dxf() -> str:
    pairs = [
        (999, NOTICE), (0, "SECTION"), (2, "HEADER"), (9, "$ACADVER"), (1, "AC1027"), (9, "$INSUNITS"), (70, "4"),
        (0, "ENDSEC"), (0, "SECTION"), (2, "ENTITIES"),
        (0, "LINE"), (8, "0"), (10, "0.0"), (20, "0.0"), (11, "100.0"), (21, "0.0"),
        (0, "CIRCLE"), (8, "0"), (10, "50.0"), (20, "50.0"), (40, "10.0"),
        (0, "TEXT"), (8, "0"), (10, "0.0"), (20, "0.0"), (40, "5.0"), (1, "MATERIAL: Q345B"),
        (0, "TEXT"), (8, "0"), (10, "0.0"), (20, "9.0"), (40, "5.0"), (1, "%%c20 %%p0.05"),
        (0, "MTEXT"), (8, "0"), (10, "0.0"), (20, "20.0"), (40, "5.0"),
        (1, "{\\fArial|b0|i0;SURFACE FINISH: Hot-dip galvanized\\PTOLERANCE: ISO 2768-m}"),
        (0, "ENDSEC"), (0, "EOF"),
    ]
    return "".join(f"{code:>3}\n{value}\n" for code, value in pairs)


# ---------------------------------------------------------------------------
# All files
# ---------------------------------------------------------------------------


def text_fixtures() -> Dict[str, bytes]:
    """Fixtures that need only the standard library."""
    title = [NOTICE]
    en_rows: List[List[object]] = [title, ["Delivery date", 46461, None, "Incoterms", "CIF Hamburg"], [], *BOM_EN,
                                   ["Total", None, None, None, 2000]]
    zh_rows: List[List[object]] = [title, ["交货日期", "2027年4月20日", None, "贸易条款", "CIF 鹿特丹港"], [], *BOM_ZH]
    hidden = [["Part Name", "Qty"], ["Hidden part", 7]]
    csv_en = "\r\n".join([
        NOTICE, "", "Delivery date,2027-03-15", "Destination,\"Hamburg, Germany\"", "",
        *(",".join(f'"{v}"' for v in row) for row in BOM_EN), "", "Certificates required: ISO 9001 and RoHS",
    ])
    csv_zh = "\r\n".join([NOTICE, "交货日期,2027年4月20日", "目的港,鹿特丹", "", *(",".join(map(str, row)) for row in BOM_ZH)])
    docx_en = (
        _paragraph(NOTICE)
        + _paragraph("Dear supplier, please quote 2,000 pcs of injection molded covers as per drawing TF-IM-778 Rev A.")
        + _paragraph("Material: PA66-GF30. Surface finish: VDI 27. Tolerance: DIN 16742 TG5",
                     hidden="Quantity: 999999 pcs")
        + _word_table([["Part name", "Part No.", "Qty", "Material"], ["Top cover", "TF-TC-1", "2000 pcs", "PA66-GF30"],
                       ["Bottom cover", "TF-BC-1", "2000 pcs", "PA66-GF30"]])
        + _paragraph("Delivery: 6 weeks after order. DAP Munich, Germany. RoHS and REACH compliant.")
    )
    docx_zh = (
        _paragraph(NOTICE)
        + _paragraph("您好，我们需要采购300套钣金机箱，请报价。")
        + _paragraph("材质：SPCC；表面处理：喷粉；公差：±0.2mm；图号：TF-BJ-2027")
        + _paragraph("交货日期：2027年5月20日，目的港：鹿特丹，需要CE认证和材质证明。")
    )
    return {
        "TEST_FIXTURE_rfq_en.pdf": rfq_pdf(),
        "TEST_FIXTURE_bom_en.xlsx": make_xlsx([
            ("BOM", _sheet_xml(en_rows, dates=["B2"], formulas={"E8": "SUM(E5:E7)"}), False),
            ("Lookup", _sheet_xml(hidden), True),
        ]),
        "TEST_FIXTURE_bom_zh.xlsx": make_xlsx([("物料清单", _sheet_xml(zh_rows), False)]),
        "TEST_FIXTURE_macro.xlsm": make_xlsx(
            [("BOM", _sheet_xml([title, *BOM_EN]), False)],
            extra=[("xl/vbaProject.bin", b"TEST FIXTURE: placeholder, not a VBA project")],
        ),
        "TEST_FIXTURE_bom_en.csv": csv_en.encode("utf-8"),
        "TEST_FIXTURE_bom_zh_gb18030.csv": csv_zh.encode("gb18030"),
        "TEST_FIXTURE_rfq_en.docx": make_docx(docx_en),
        "TEST_FIXTURE_rfq_zh.docx": make_docx(docx_zh),
        "TEST_FIXTURE_bracket.step": STEP.encode("ascii"),
        "TEST_FIXTURE_bracket.igs": iges().encode("ascii"),
        "TEST_FIXTURE_plate.dxf": dxf().encode("utf-8"),
        "TEST_FIXTURE_plate.dwg": b"AC1032" + b"\x00" * 6 + NOTICE.encode("ascii"),
    }


def xls() -> bytes:
    import xlwt

    book = xlwt.Workbook(encoding="utf-8")
    sheet = book.add_sheet("Parts")
    sheet.write(0, 0, NOTICE)
    sheet.write(1, 0, "Delivery date")
    sheet.write(1, 1, 46568, xlwt.easyxf(num_format_str="YYYY-MM-DD"))
    rows = [["No.", "Part name", "Material", "Quantity", "Drawing"], [1, "Gear box housing", "HT250", 25, "TF-GB-01"],
            [2, "Cover plate", "Q345", 50, "TF-GB-02"]]
    for r, row in enumerate(rows, start=3):
        for c, value in enumerate(row):
            sheet.write(r, c, value)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def main() -> None:
    files = text_fixtures()
    files["TEST_FIXTURE_bom.xls"] = xls()
    files["TEST_FIXTURE_scan.png"], files["TEST_FIXTURE_scan.pdf"] = scan_images()
    for name, data in files.items():
        (HERE / name).write_bytes(data)
        print(f"{name}: {len(data)} bytes")


if __name__ == "__main__":
    main()
