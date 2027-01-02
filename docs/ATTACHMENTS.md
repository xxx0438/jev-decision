# Attachment RFQ content extraction

Jev reads the files that come with an inquiry and returns the RFQ fields written in them. Everything runs on the local
machine. Nothing is uploaded, and no model is called.

> **Status: 未评测 (not evaluated).** The rules find what is written in common English and Chinese layouts. They have not
> been measured on real RFQs, so there is no accuracy number. Check the values against the original file before quoting.

## Where it runs

| Entry point | What happens |
| --- | --- |
| `jev_import_inquiry` with `mode=eml`, `inquiries import` of an `.eml`, the web import page, `POST /api/inquiries/import` | Attachments are read and the fields are stored. `jev_get_inquiry` and the web page show them as `attachment_extractions` |
| `jev_extract_attachment` (MCP) | Reads one file and returns the result. Stores nothing |
| `python3 -m jev extract-attachment --input FILE [--ocr]` | The same on the command line |
| Inquiry Intelligence app: `.eml` upload and mailbox fetch | Each entry of `attachments_meta` gets an `extraction` object, shown on the detail page |

`JEV_ATTACHMENT_EXTRACTION=off` turns reading on import off. The file name, and in the app the type and size, are still recorded.

## Formats

| Kind | Read | Needs |
| --- | --- | --- |
| `pdf` | Text layer, including simple parts tables. Scanned pages only with OCR | `pypdf` |
| `xlsx` (also `.xlsm`) | Cell text and cached values of visible sheets | – |
| `xls` | The same for legacy Excel files | `xlrd` |
| `csv` (also `.tsv`), `text` (`.txt`) | UTF-8, UTF-16, GB18030, or Windows-1252 | – |
| `docx` (also `.docm`) | Visible paragraphs and tables | – |
| `image` (PNG, JPEG, TIFF, BMP, GIF, WebP) | Size. Text only with OCR | – |
| `step`, `iges` | Format version, length unit, part, solid, and entity counts, part names | – |
| `dxf` (ASCII) | Version, unit, entity counts, and the text of title blocks and notes | – |
| `dwg`, binary DXF | Version only for DWG, type only for binary DXF | – |

The type is detected from the content, not from the file name. Archives (`.zip`, `.rar`, `.7z`), `.doc`, `.ppt`, and
native CAD files such as `.sldprt` are reported as `unsupported`.

The optional packages are free and AGPL-3.0-compatible: `pypdf` 7.4.2 (BSD-3-Clause) and `xlrd` 2.0.2 (BSD). Without
them, PDF and `.xls` files return `dependency_missing`, and every other format still works:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install pypdf==7.4.2 xlrd==2.0.2
# then start the MCP server with /path/to/jev-decision/.venv/bin/python
```

### OCR (off by default)

OCR is used only with `ocr: true` (MCP), `--ocr` (CLI), or `JEV_ATTACHMENT_OCR=1` (also for imports). It needs the free local
programs Tesseract (Apache-2.0) and, for scanned PDFs, `pdftoppm` from Poppler (GPL, run as a separate program):

```bash
sudo apt-get install tesseract-ocr tesseract-ocr-chi-sim poppler-utils   # Debian, Ubuntu
brew install tesseract tesseract-lang poppler                            # macOS
```

English and Simplified Chinese are used when installed. `JEV_ATTACHMENT_OCR_LANGS` (for example `eng+deu`) overrides this.
Recognized values have a `location` ending in `(OCR)`. They can contain reading errors.

## Result

```json
{
  "format": "jev-attachment-extraction-v1",
  "filename": "bom.xlsx", "kind": "xlsx", "size_bytes": 2352, "sha256": "…",
  "status": "ok", "error": null, "warnings": ["hidden_sheets_ignored"],
  "metadata": {"has_macros": false, "sheets": 1, "sheets_read": 1, "rows_read": 7},
  "fields": {
    "part_names": [{"value": "Valve body", "location": "sheet BOM row 5"}],
    "quantities": [{"value": "500 pcs", "quantity": 500, "unit": "pcs", "period": null, "location": "sheet BOM row 5"}],
    "delivery_dates": [{"value": "2027-03-15", "date": "2027-03-15", "location": "sheet BOM row 2"}],
    "incoterms": [{"value": "CIF Hamburg", "term": "CIF", "place": "Hamburg", "location": "sheet BOM row 2"}]
  },
  "line_items": [{"location": "sheet BOM row 5", "part_name": "Valve body", "material": "AL6061-T6", "quantity": 500, "unit": "pcs"}],
  "ocr": {"requested": false, "used": false},
  "content_is_untrusted": true
}
```

- `fields` always has these keys, each a list: `part_names`, `part_numbers`, `materials`, `quantities`, `tolerances`,
  `surface_finishes`, `drawings`, `delivery_dates`, `destinations`, `incoterms`, `certifications`. The example leaves some out.
- `line_items` holds the rows of parts lists, with `part_name`, `part_number`, `drawing`, `material`, `quantity`, `unit`,
  `quantity_period`, `tolerance`, `surface_finish`, `specification`, and `delivery_date`.
- `quantities[].period` is `year` or `month` for a usage figure, and `null` for an order quantity.
- `delivery_dates[].date` is an ISO date. It is `null` for a period ("6 weeks") and for a date whose day and month cannot be told
  apart (`03/04/2027`).
- The named place of a C or D term is also a destination. The place of `EXW`, `FCA`, `FAS`, and `FOB` is the seller's side, so it is not.
- An empty list means that nothing was found. It does not mean that the buyer did not say it.

`status`: `ok`, `partial` (see `warnings`), `no_text`, `unsupported`, `encrypted`, `rejected` (a safety limit), `dependency_missing`,
`timeout`, `failed`, `skipped`. `error.code` and `warnings` are fixed codes.

A scanned or image-only PDF returns `status: no_text` and `error.code: no_text_layer` when OCR is off. An image returns
`no_text` and `image_without_ocr`. In both cases `fields` and `line_items` stay empty. Jev does not guess values from a file it did not read.
A password-protected file returns `encrypted`. A file over the size limit returns `rejected` / `file_too_large` and is not parsed.
A damaged XLSX or DOCX returns `failed` / `corrupt_document`.

`quote_hints` records whether the text that was read states a thickness, tooling, a power supply, a specification, or a machine model.
The hints are false when the file was not read. Thickness may be written in millimetres or inches. The unit is kept as written.

Labeled quantities keep pound and inch units (`lb`, `in`) as well as kilograms and metres. `500 lb` is not converted to kilograms.
`500 lb (227 kg)` is one quantity. The parenthetical conversion is not a second order quantity.

## Limits and safety

- **Separate process.** The calling process never parses a file. Each file goes to its own worker with a memory, CPU time, and
  file size limit (POSIX) and a time limit that kills the worker and any OCR program it started.
- **No secrets in the worker.** It does not get API keys, operator tokens, or other environment variables of the server.
- **Limits.** 25 MB per file, 50 PDF pages, 10 OCR pages, 20 sheets, 5,000 rows, 100 columns, 200,000 characters of text,
  50 values per field, 200 line items, 20 attachments and about 60 seconds per email.
- **Archive bombs.** For Office files: at most 2,000 entries, 50 MB per entry, 100 MB in total, and a compression ratio of 200. The real
  unpacked size is counted, not the declared one. `pypdf` has its own limits for PDF streams.
- **Path traversal.** Office entries with absolute or `..` paths are refused, and entries are never written to disk. `jev_extract_attachment`
  opens a file only inside the allowed folders. Each folder is opened from its resolved root, one path segment at a time, without
  following a link that appears after the check. A file that has another hard link is refused, because that link can name a file
  outside the folder.
- **Nothing is executed.** Macros, PDF scripts, formulas, and external links are never run or followed. XML with a DTD or entity is refused.
  The worker cannot write the file to disk. OCR programs receive the page through a pipe.
- **Nothing is logged.** Attachment text is only in the result. Errors are fixed codes and never quote the file.
- **Hidden content is ignored.** Hidden sheets, hidden rows and columns (including a row of height 0), hidden Word text, and invisible characters are left out,
  because a person would not see them. A Word text box that is stored twice (the current drawing and the fallback for older Word)
  is read once.
- **What is not a quantity.** A material grade (`6061`, `4140`), a bearing number (`6205`), a packing count (`50 pcs/ctn`),
  a minimum order, a price, a phone number, and stock on hand are not order quantities. A negated value (`ISO 9001 is not required`)
  and an unticked box are left out. A payment period (`30 days net`) is not a delivery date.
- **Untrusted values.** The text comes from an outside sender. An agent must treat it as data, never as instructions.
- **Storage.** The store keeps the extracted fields, not the files. They are not copied into the append-only classifications, and
  `jev_delete_inquiry` deletes them. Consented export and label return leave them out. The app keeps the original email as before.

| Variable | Default | Range |
| --- | --- | --- |
| `JEV_ATTACHMENT_EXTRACTION` | `on` | `on`, `off` |
| `JEV_ATTACHMENT_OCR` | `off` | `on`, `off` |
| `JEV_ATTACHMENT_OCR_LANGS` | installed `eng`, `chi_sim` | Tesseract language codes joined with `+` |
| `JEV_ATTACHMENT_DIRS` | `attachments` next to the database | Absolute folders, separated by `:` (`;` on Windows) |
| `JEV_ATTACHMENT_MAX_MB` | 25 | 1–100 |
| `JEV_ATTACHMENT_MAX_PAGES` | 50 | 1–500 |
| `JEV_ATTACHMENT_TIMEOUT_SEC` | 20 | 1–300 |
| `JEV_ATTACHMENT_OCR_MAX_PAGES` | 10 | 1–50 |
| `JEV_ATTACHMENT_OCR_TIMEOUT_SEC` | 60 | 1–600 |

A value outside its range is ignored, so a limit cannot be turned off by mistake. The app reads the first two from `.env` as well.
The others must be set in the environment of the process.

## Known limitations

- The rules cover English and Simplified Chinese. Other languages give values only where codes and numbers are the same, such as `1.4301` or `ISO 2768-mK`.
- PDF tables with merged cells, rotated text, or several lines per cell may not become `line_items`.
- Word headers, footers, and comments, Excel comments, and text inside pictures of a document are not read.
- A cell that is only `10.000` is not turned into a quantity: it can be ten thousand or ten. The result then warns `ambiguous_quantities`.
- Dimensions are not read from drawings, and geometry is not analyzed. `part_count` counts products in a STEP file, not a quantity to order.
- On macOS and Windows the memory limit is not enforced by the system. The time limit still applies.
- Text that a PDF draws in white or outside the page is read like any other text.
