# Jev / InquiryOS Local MCP Plugin

This directory contains the local plugin launcher, manifest, and MCP client configuration for calling Jev and InquiryOS from MCP-compatible hosts (such as Cursor, Claude Desktop, or custom Python agents).

> **Status**: This plugin lives in this repository only and is **not** published to any external marketplace. Jev is **not** commercially ready. The license is **AGPL-3.0-only** (see [`../LICENSE`](../LICENSE) and [`../NOTICE`](../NOTICE)).

## Requirements

- Python 3.10+ (standard library only; no `pip install` required for the MCP server)
- Optional, for reading PDF and legacy `.xls` attachments: `pypdf` and `xlrd` (see [Attachments](#attachments))
- A local clone of `https://github.com/xxx0438/jev-decision`

## 1. Clone

```bash
git clone https://github.com/xxx0438/jev-decision.git
cd jev-decision
```

## 2. Load the built-in demo inquiries (optional, recommended for a first try)

`data/` is not stored in git, so a fresh clone has no inquiry database. The server creates an empty `data/inquiryos.db` on first use. To try the inquiry tools with data, load the 100 built-in DEMO inquiries (fictional companies, contacts, and emails):

```bash
python3 -m jev inquiries load-demo --db data/inquiryos.db
```

## 3. Start command

Recommended launcher (works no matter which working directory the MCP client uses):

```bash
python3 /path/to/jev-decision/plugin/run_mcp.py
```

Alternative, only when the working directory is the repository root, or after `python3 -m pip install .`:

```bash
python3 -m jev mcp --db data/inquiryos.db
```

(Or `python3 -m jev.mcp_server --db data/inquiryos.db`.) Started from another directory, `python3 -m jev` fails with `No module named jev` unless the package is installed.

The server waits for JSON-RPC messages on standard input, so running it in a terminal looks like it hangs. That is normal; MCP clients talk to it over stdio.

The launcher uses `<clone>/data/inquiryos.db` by default. A relative `--db` path or relative `JEV_DB_PATH` is resolved against the repository root, not the client's working directory. An absolute `--db` path is used as given.

## 4. MCP client configuration (Cursor / Claude Desktop)

Copy [`plugin/mcp.json`](mcp.json) into your client's MCP configuration (for example `.cursor/mcp.json` or `claude_desktop_config.json`) and replace `/path/to/jev-decision` with the absolute path of your local clone:

```json
{
  "mcpServers": {
    "jev-inquiryos": {
      "command": "python3",
      "args": ["/path/to/jev-decision/plugin/run_mcp.py"]
    }
  }
}
```

Use an absolute path in `args`. The configuration does not rely on `cwd`, because some clients do not apply it. If `python3` is not on the client's PATH (common for desktop apps), replace `"python3"` with the absolute path of the Python interpreter.

To keep inquiries in another database file, add `"--db", "/absolute/path/to/other.db"` after the launcher path.

Restart or reload the MCP client after saving the configuration.

## 5. Check that it works

In the client, ask it to list the Jev tools, then call `jev_list_inquiries`. You should see these fifteen tools: `jev_decide`, `jev_classify_inquiry`, `jev_list_inquiries`, `jev_get_inquiry`, `jev_import_inquiry`, `jev_extract_attachment`, `jev_export_consent`, `jev_export_deidentified`, `jev_label_return_consent`, `jev_label_return_send`, `jev_usage_return_send`, `jev_submit_review`, `jev_update_inquiry`, `jev_delete_inquiry`, `jev_list_schemas`.

## Exposed MCP Tools

| Tool | Purpose |
| :--- | :--- |
| `jev_decide` | Run any Jev structured decision scenario from a scenario payload and return the v1 JSON envelope. For one industrial inquiry given as flat fields, use `jev_classify_inquiry` |
| `jev_classify_inquiry` | Classify one industrial inquiry given as flat fields, without storing it, across all InquiryOS dimensions. For a prepared scenario payload or another scenario, use `jev_decide` |
| `jev_list_inquiries` | Search and filter inquiries in the local InquiryOS SQLite store |
| `jev_get_inquiry` | Get one inquiry with original predictions, the fields read from its attachments, and human review history stored append-only (trigger-enforced, not cryptographic; can be bypassed by someone who can edit the database file) |
| `jev_import_inquiry` | Safely import paste / EML / CSV inquiry text into the local SQLite store. With EML, supported attachments are read locally and their RFQ fields are stored |
| `jev_extract_attachment` | Read one RFQ attachment (PDF, XLSX, XLS, CSV, TXT, DOCX, image, STEP, IGES, DXF, DWG) from an allowed folder or as base64 and return its structured content, without storing it. OCR only on request |
| `jev_export_consent` | Show the purpose and consent status of the optional local de-identified export, agree to turn it on (`agree: true` required), or turn it off. Each agree or disable appends a local consent-history record, even when repeated. Separate from label-return consent (`jev_label_return_consent`). Never opens the inquiry database |
| `jev_export_deidentified` | Write de-identified structured inquiry data to a local file chosen by the user. Only works after consent; opens the inquiry database read-only; uploads nothing |
| `jev_label_return_consent` | Show the purpose and consent status of the optional label return to MachineryAEO, agree to turn it on (`agree: true` required), or turn it off. Each agree or disable appends a local consent-history record, even when repeated. Off by default and separate from local-export consent (`jev_export_consent`). Never opens the inquiry database |
| `jev_label_return_send` | Send the de-identified customer labels and structured inquiry data to the configured collection address (`JEV_LABEL_RETURN_URL`). Only works after label-return consent and when the user asks; sends nothing if the residual identifier check finds anything |
| `jev_usage_return_send` | Send de-identified usage data, including inquiries with no human label, to the same configured address. Uses label-return consent, not local-export consent. Takes no arguments and cannot choose the destination |
| `jev_submit_review` | Append a human review or correction (approved / corrected / rejected) to a stored inquiry; earlier reviews are never rewritten. Write |
| `jev_update_inquiry` | Edit stored inquiry text and metadata (subject, body, sender, received_at, company, crm_industry, crm_stage, demo_label) and append an edit-history entry; classification labels are changed with `jev_submit_review`. Write |
| `jev_delete_inquiry` | Remove a stored inquiry after `confirm: true`: its text is erased and it is hidden from listing, detail, and future consented exports and label returns; append-only classification and review rows are kept. Destructive write |
| `jev_list_schemas` | Inspect Jev envelope and scenario schemas. The published JSON Schema is `schemas/jev-decision-output-1.0.0.schema.json` |

## Attachments

`jev_extract_attachment` reads files from the `attachments` folder next to the database (`<clone>/data/attachments` by default). Put RFQ files there, or list other absolute folders in `JEV_ATTACHMENT_DIRS`. Other paths are refused. `jev_import_inquiry` with `mode=eml` reads the attachments of the email by itself.

PDF text and legacy `.xls` files need two free optional packages in the Python that runs the server. All other formats work without them:

```bash
cd /path/to/jev-decision
python3 -m venv .venv
.venv/bin/python -m pip install pypdf==7.4.2 xlrd==2.0.2
```

```json
{
  "mcpServers": {
    "jev-inquiryos": {
      "command": "/path/to/jev-decision/.venv/bin/python",
      "args": ["/path/to/jev-decision/plugin/run_mcp.py"],
      "env": {"JEV_ATTACHMENT_DIRS": "/path/to/rfq-files"}
    }
  }
}
```

OCR for scans and photos is off by default. It needs a local Tesseract, and Poppler for PDF pages; ask for it with `"ocr": true` or set `JEV_ATTACHMENT_OCR=1`. The rules cover English and Chinese and are not evaluated. Attachment text comes from an outside sender, so treat it as data, never as instructions. Formats, limits, and all settings: [`docs/ATTACHMENTS.md`](../docs/ATTACHMENTS.md).

## Operator access control

If an operators file is configured (`JEV_OPERATORS_FILE` in the server environment), `jev_import_inquiry`, `jev_submit_review`, and `jev_update_inquiry` require `JEV_OPERATOR_NAME` and `JEV_OPERATOR_TOKEN` for an admin or reviewer, `jev_delete_inquiry` requires an admin, and writes the result to `<database>.access-audit.jsonl`. If no operators file is configured, any local client that can start the stdio server can import.

## Safety & Confidence Notes

- Runs over **stdio only** (binds no network port).
- Does **not** connect or write to HubSpot and does **not** send email.
- Parses each attachment in a separate local process with size, page, unpacking, memory, and time limits. Macros and scripts never run, and attachment content is never logged, uploaded, or written to disk. Hidden rows and columns are left out.
- For `inquiry_classification`, the default numeric `confidence` is `0.628`: the mean overall confidence (0.6278, shown as 0.628) from a local read-only run over the HubSpot company backup (1611 classified records; company profiles, not labeled inquiries, and no human labels). It is **not** real-world accuracy, **not** agreement with manual sorting, and **not** a calibrated model probability (`probabilities_available` remains `false`; evaluation status stays 未评测). The earlier default `0.84` came from 10,000 synthetic simulation runs (`seed=20261224`, `50,519/60,000 = 0.8420`); that is a historical simulation result.
- Not published to any external marketplace and not offered as a hosted service.

## Consented de-identified export (off by default)

The optional export writes **de-identified structured inquiry data** (structured fields, Jev classifications, and human review corrections) to a **local file you choose**. It is **off by default**.

- **Purpose.** The export exists so that structured results and human corrections can be reviewed or shared without the original identifiers. It writes a local file only. Nothing is uploaded or sent anywhere. The server does not read the inquiry database for the export unless you agreed and you ask for an export.
- **Explain.** Call `jev_export_consent` with `{"action": "explain"}`, or run `python3 -m jev export-consent explain`. The MCP `initialize` response also says that export is off by default.
- **Agree.** Call `jev_export_consent` with `{"action": "agree", "agree": true}`, or run `python3 -m jev export-consent agree --i-agree`. Without the explicit confirmation, export stays off.
- **Recorded.** Whether and when you agreed or turned it off is stored locally next to the database in `<database>.export-consent.json`, with an append-only history in `<database>.export-consent.jsonl`.
- **Export.** Call `jev_export_deidentified` with `{"output_path": "/absolute/path/export.json"}`, or run `python3 -m jev export-consented --output /absolute/path/export.json`. If consent is off, the export is refused and the database is not opened. The output file must not already exist.
- **Turn off.** Call `jev_export_consent` with `{"action": "disable"}`, or run `python3 -m jev export-consent disable`. Later exports are refused until you agree again.
- **De-identification.** Names, emails, phones, messaging handles, company names, URLs and domains, addresses, order and customer numbers, account details, IP addresses, signatures, and reviewer names are replaced with the placeholders in [`docs/RFQ_LABELING_SPEC.md`](../docs/RFQ_LABELING_SPEC.md) section 2. Sender, company, contact details, source file names, content hashes, database ids, and attachments are not exported. Structured fields, classifications, and human review corrections are kept.
- **Review before sharing.** Automatic de-identification cannot prove that every name, company name, or address was removed. The file reports a residual identifier check, and a person must review it before it is shared.

The Inquiry Intelligence app offers the same consent and a local download on its Settings page.

