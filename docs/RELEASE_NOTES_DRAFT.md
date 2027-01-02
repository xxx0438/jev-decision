# Draft release notes

These notes describe the next version of Jev / InquiryOS. They are a draft. Nothing here is a published release, and no tag has been created.

Copyright (C) 2026 MachineryAEO. License: AGPL-3.0-only.

## What this version adds

- Attachment RFQ extraction for PDF text, Excel, CSV, Word, and basic CAD metadata. OCR stays optional and off.
- `missing_fields` and `quote_readiness` on `inquiry_triage` and `inquiry_classification`.
- Product categories for injection molding, sheet metal, heavy machinery, construction machinery, engineering vehicles, mechanical equipment, transportation equipment, and spare parts.
- A published JSON Schema for the decision envelope: `schemas/jev-decision-output-1.0.0.schema.json`. `schema_version` remains `1.0.0`.
- Consented de-identified usage return. It stays off until the user agrees to label return. Local export consent does not authorize a send.

## Fail-closed reading

- A scanned PDF or an image returns `no_text` and empty fields unless OCR is turned on and finds text.
- Password-protected files return `encrypted`.
- Files over the size limit are rejected before they are parsed.
- Damaged Office files return `failed` and empty fields.
- An unread attachment does not fill quote fields, and an unread drawing does not supply tolerance or thickness.
- Metric and imperial units are kept as written. They are not converted.

## Evaluation

The rules are not evaluated (未评测). There is no accuracy number. The real-inquiry evaluation set was not run.

## Compatibility

Existing decision fields are unchanged. `missing_fields` and `quote_readiness` are optional in the schema so older stored decisions still validate. The MCP server has 15 tools, including `jev_usage_return_send`. Automatic de-identification cannot prove that every identifier was removed. A residual identifier blocks the send.
