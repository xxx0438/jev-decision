# Jev / InquiryOS Local MCP Plugin

This directory contains the local plugin launcher, manifest, and MCP client configuration for calling Jev and InquiryOS from MCP-compatible hosts (such as Cursor, Claude Desktop, or custom Python agents).

> **Status**: This plugin lives in this repository only and is **not** published to any external marketplace. Jev is **not** commercially ready. The license is **AGPL-3.0-only** (see [`../LICENSE`](../LICENSE) and [`../NOTICE`](../NOTICE)).

## Requirements

- Python 3.10+ (standard library only; no `pip install` required for the MCP server)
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

In the client, ask it to list the Jev tools, then call `jev_list_inquiries`. You should see these thirteen tools: `jev_decide`, `jev_classify_inquiry`, `jev_list_inquiries`, `jev_get_inquiry`, `jev_import_inquiry`, `jev_export_consent`, `jev_export_deidentified`, `jev_label_return_consent`, `jev_label_return_send`, `jev_submit_review`, `jev_update_inquiry`, `jev_delete_inquiry`, `jev_list_schemas`.

## Exposed MCP Tools

| Tool | Purpose |
| :--- | :--- |
| `jev_decide` | Turn a prepared scenario payload into a decision; stores nothing. Instead use `jev_classify_inquiry` for one inquiry as flat fields, or `jev_import_inquiry` to store one. |
| `jev_classify_inquiry` | Classify one industrial inquiry given as flat fields; stores nothing. Instead use `jev_decide` for a prepared scenario payload, or `jev_import_inquiry` to store one. |
| `jev_list_inquiries` | Search, filter, and sort stored inquiries to get their IDs. |
| `jev_get_inquiry` | Read one inquiry with its predictions and review and edit history. Database triggers enforce append-only history; direct edits to the database file can bypass them. |
| `jev_import_inquiry` | Classify and store paste, EML, or CSV inquiries in local SQLite, skipping duplicates. To avoid storing, use `jev_classify_inquiry` (flat fields) or `jev_decide` (prepared scenario payload) instead. |
| `jev_export_consent` | Read, grant, or withdraw consent for local de-identified exports (off by default; granting needs `agree: true`). Every agree or disable call appends consent history. Separate from `jev_label_return_consent`. |
| `jev_export_deidentified` | After local-export consent, write all non-deleted inquiries to a new user-chosen local de-identified file; uploads nothing. |
| `jev_label_return_consent` | Read, grant, or withdraw consent to send labels to MachineryAEO (off by default; granting needs `agree: true`). Every agree or disable call appends consent history. Separate from `jev_export_consent`. |
| `jev_label_return_send` | At the user's request and with label-return consent, send de-identified reviewed labels to `JEV_LABEL_RETURN_URL`; sends nothing if residual identifiers are found. |
| `jev_submit_review` | Append a human review or correction (approved / corrected / rejected) to one inquiry, preserving earlier reviews. |
| `jev_update_inquiry` | Edit text and metadata of one inquiry (subject, body, sender, received_at, company, crm_industry, crm_stage, demo_label) and record the edit. Use `jev_submit_review` for classification labels. |
| `jev_delete_inquiry` | Permanently delete one inquiry after `confirm: true`. **Irreversible.** Erases content and hides it from reads and future exports and label returns; retains a tombstone with classification and review rows. |
| `jev_list_schemas` | Read Jev decision output schemas. |

Each review, update, or delete call affects one inquiry; there are no batch tools for these operations. Only a CSV import with `jev_import_inquiry` stores multiple inquiries in one call. Evaluation against human labels is available only through the separate CLI (`python3 -m jev evaluate`); no MCP tool performs it.

## Operator access control

If an operators file is configured (`JEV_OPERATORS_FILE` in the server environment), `jev_import_inquiry`, `jev_submit_review`, and `jev_update_inquiry` require `JEV_OPERATOR_NAME` and `JEV_OPERATOR_TOKEN` for an admin or reviewer, `jev_delete_inquiry` requires an admin, and writes the result to `<database>.access-audit.jsonl`. If no operators file is configured, any local client that can start the stdio server can import.

## Safety & Confidence Notes

- Runs over **stdio only** (binds no network port).
- Does **not** connect or write to HubSpot and does **not** send email.
- For `inquiry_classification`, default `confidence` `0.628` (rounded from 0.6278) is the mean from a local read-only run over the HubSpot company backup (1611 company profiles without human labels), **not** accuracy or a model probability (`probabilities_available` remains `false`). The earlier default `0.84` came from 10,000 synthetic simulation runs (`seed=20261224`, `50,519/60,000 = 0.8420`); that is a historical simulation result.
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

