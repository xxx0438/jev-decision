# Attachment test fixtures

**TEST FIXTURES ONLY.** Every file here is hand-made and fictional. None of it comes from a real buyer, RFQ, or
drawing. The files check that each format can be read and that the safety limits hold.

They are not an evaluation set. Passing these tests says nothing about accuracy on real RFQs, and no accuracy
number may be derived from them. Jev's evaluation status stays 未评测.

`build_fixtures.py` writes all files. Most need only the standard library; the `.xls` file needs `xlwt`, and the
two scan images need `Pillow` and the DejaVu Sans font. The tests read the committed files and do not run the script.

| File | Content |
| --- | --- |
| `TEST_FIXTURE_rfq_en.pdf` | Two pages with a text layer: RFQ text, a parts table, and a second page of terms |
| `TEST_FIXTURE_scan.pdf`, `TEST_FIXTURE_scan.png` | The same picture of text, for OCR; no text layer |
| `TEST_FIXTURE_bom_en.xlsx` | Parts list with a date cell, a formula with a cached value, and a hidden sheet |
| `TEST_FIXTURE_bom_zh.xlsx` | Chinese parts list |
| `TEST_FIXTURE_macro.xlsm` | Workbook with a placeholder `vbaProject.bin`. It is not a real macro |
| `TEST_FIXTURE_bom.xls` | Legacy Excel parts list |
| `TEST_FIXTURE_bom_en.csv`, `TEST_FIXTURE_bom_zh_gb18030.csv` | Parts lists in UTF-8 and GB18030 |
| `TEST_FIXTURE_rfq_en.docx`, `TEST_FIXTURE_rfq_zh.docx` | RFQ letters with a table; the English one has hidden text |
| `TEST_FIXTURE_bracket.step`, `TEST_FIXTURE_bracket.igs`, `TEST_FIXTURE_plate.dxf`, `TEST_FIXTURE_plate.dwg` | Minimal CAD files for metadata. The DWG is only a version header |
