# InquiryOS inside Jev — Phase 0 notes and Phase 1 status

InquiryOS is Jev. It lives in this repository (`xxx0438/jev-decision`) only; there is no separate InquiryOS project.
InquiryOS uses Jev as the structured decision engine for industrial inquiry classification.

## Phase 0: architecture notes

- **Decision engine**: `jev/` (standard library only). Existing scenarios stay unchanged. Scenario
  `inquiry_classification` returns the InquiryOS dimensions.
- **Store**: `jev/inquiry_store.py`, SQLite via `sqlite3`.
  - `inquiries`: one row per imported record, with the original input payload kept as JSON, source file/location,
    and `is_demo` / `demo_label`. Duplicate imports are skipped by a SHA-256 hash of the payload.
  - `classifications`: append-only. Each import stores the full original output envelope of both
    `inquiry_triage` and `inquiry_classification`, with backend, mode, model and version. A re-run adds a new
    version and keeps the old ones. **Original Jev predictions are never overwritten.**
  - `reviews`: append-only human review and correction history. Each review records `reviewer`, `status`
    (`approved`, `corrected`, `rejected`), `corrected_fields` (`{field: {from, to}}`), the resulting
    `effective_decision`, `note`, and UTC timestamp, referencing the inquiry and classification row.
  - `attachment_extractions`: RFQ fields read from the attachments of an imported `.eml` (see [`ATTACHMENTS.md`](ATTACHMENTS.md)). The files
    are not stored. Deleting an inquiry deletes these rows; consented export and label return leave them out.
  - Configurable taxonomies are supported through an optional config (see below). Engineering review and CRM sync are not built yet.
- **Interfaces**: CLI `python3 -m jev inquiries ...`, `python3 -m jev simulate`, and local stdlib web pages / JSON
  endpoints (`jev/inquiry_web.py`, `jev/server.py`) for browsing, importing (paste, EML, CSV), and human review.
  The FastAPI Stage 0 skeleton in `app/` is unchanged and still only has `/api/v1/health`.
- **Backends**: `heuristic` (offline deterministic rules, default), `mock_example` (labeled demo preset),
  `llm` (OpenAI-compatible / xAI chat completions, only when a key is set). No TypeSafe backend exists in this repo.
- **Out of scope for now**: Gmail/email connection, HubSpot connection or writes. HubSpot internal testing is a
  later step, only after a commercially usable version and only for approved records.

## InquiryOS classification dimensions (`inquiry_classification`)

| Field | Values |
| :--- | :--- |
| `inquiry_type` | `rfq`, `product_inquiry`, `quote_follow_up`, `order_status`, `delivery_inquiry`, `technical_support`, `partnership`, `marketing`, `spam`, `other`, `unknown` |
| `customer_type` | `manufacturer`, `distributor`, `trading_company`, `end_user`, `procurement_agent`, `service_provider`, `other`, `unknown` |
| `industry` | `machinery`, `automotive`, `electronics`, `metal_fabrication`, `construction`, `packaging`, `energy`, `other`, `unknown` |
| `product_category` | `cnc_machinery`, `industrial_machinery`, `spare_parts`, `tools`, `industrial_automation`, `electrical_equipment`, `injection_molding`, `sheet_metal`, `metal_fabrication`, `heavy_machinery`, `construction_machinery`, `engineering_vehicles`, `mechanical_equipment`, `transportation_equipment`, `other`, `unknown` |
| `buying_stage` | `early_research`, `comparing_suppliers`, `requesting_quotation`, `negotiation`, `ready_to_order`, `existing_order`, `after_sales`, `unknown` |
| `purchase_intent_score` | integer 1–5 (rule score, not a probability) |
| `urgency_score` | integer 1–5 (rule score, not a probability) |
| `is_spam` | boolean |
| `probabilities_available` | always `false` for current backends; no backend exposes class probabilities |
| `triage_inquiry_type`, `triage_next_branch`, `triage_priority` | the original `inquiry_triage` result, kept alongside |

Rules: English and Chinese keywords are supported. A dimension the text does not support is `unknown`; missing RFQ
facts are not invented.

## Default confidence

The envelope `confidence` for `inquiry_classification` (offline `heuristic` backend) uses a default numeric value
of **`0.628`**. This is the mean overall confidence (`0.6278`, shown as `0.628`) from a local read-only run over the
HubSpot company backup: `1611` classified records. Those records are company profiles, not labeled inquiries, and
there are no human labels. It is **not** real-world accuracy, **not** agreement with manual sorting, and **not** a
model probability.

### Earlier default: 10,000-run synthetic simulation (historical)

The earlier default **`0.84`** (no longer the current default) was derived from a reproducible 10,000-run synthetic
simulation (`jev/simulation.py`):

- **Command**: `python3 -m jev simulate --count 10000 --seed 20261224`
- **Seed**: `20261224`
- **Dataset**: 10,000 synthetic English (4,912) and Chinese (5,088) inquiries with generator-assigned intended labels
  (clearly labeled `SIMULATION / DEMO`, `@example.com` senders, not real customer data).
- **Scoring rule**: exact match rate averaged across all 6 generator-labeled dimensions
  (`inquiry_type`, `customer_type`, `industry`, `product_category`, `buying_stage`, `is_spam`)
  over `10,000 × 6 = 60,000` total dimension predictions.
- **Measured result**:
  - `mean_dimension_accuracy`: **`0.8420`** (`50,519 / 60,000`) -> earlier envelope default **`0.84`**
  - `exact_all_dimensions_match_rate`: `0.3816` (all 6 dimensions matched simultaneously)
  - Per dimension: `inquiry_type` `0.8977`, `customer_type` `0.7415`, `industry` `0.8094`,
    `product_category` `0.7979`, `buying_stage` `0.8054`, `is_spam` `1.0000`
  - By language: EN `0.8333` (`inquiry_type` `0.9123`), ZH `0.8504` (`inquiry_type` `0.8836`)

**Important**: Neither the current `0.628` nor the earlier simulation default `0.84` is real-world accuracy or a
calibrated model probability. `probabilities_available` stays `false`, `PROBABILITIES_UNAVAILABLE` is still emitted
in `reason_codes`, and `evaluated` stays `false` (`未评测`).

**Future work (not built in this pass)**: a dedicated downstream agent will adjust confidence in real time based on
the specific task context.

```bash
python3 -m jev decide inquiry_classification --input examples/inputs/inquiry_classification_01_zh_rfq.json
python3 -m jev batch --scenario inquiry_classification --input examples/inputs/inquiry_triage_batch.csv --output /tmp/cls.jsonl
python3 -m jev simulate --count 10000 --seed 20261224
```

## Phase 1: database, import, listing, details, search, filters, human review, demo data

```bash
# 100 labeled fictional demo inquiries (DEMO / 虚构演示数据, example.com senders)
python3 -m jev inquiries load-demo --db data/inquiryos.db

# or import JSON / JSONL / CSV / EML
python3 -m jev inquiries import --input examples/demo/inquiryos_demo_100.json --db data/inquiryos.db
python3 -m jev inquiries import --input sample.eml --db data/inquiryos.db

python3 -m jev inquiries summary --db data/inquiryos.db
python3 -m jev inquiries list --db data/inquiryos.db --inquiry-type rfq --min-intent 4
python3 -m jev inquiries list --db data/inquiryos.db --review-status unreviewed
python3 -m jev inquiries list --db data/inquiryos.db --q 订单 --sort urgency
python3 -m jev inquiries show 1 --db data/inquiryos.db

# append a human review or correction (never overwrites original Jev prediction)
python3 -m jev inquiries review 1 --status corrected --inquiry-type rfq --reviewer connie --note "Confirmed RFQ" --db data/inquiryos.db

# browse, import, and review in a browser (localhost only by default)
python3 -m jev serve --db data/inquiryos.db
# http://127.0.0.1:8765/inquiries            list + search + filters
# http://127.0.0.1:8765/inquiries/import     web import screen (paste, EML, CSV)
# http://127.0.0.1:8765/inquiries/1          detail + human review form + correction history
# GET  /api/inquiries?...  and  GET /api/inquiries/<id>
# POST /api/inquiries/import               JSON import (paste, eml, csv)
# POST /api/inquiries/<id>/reviews         JSON append-only review & correction
```

List filters: `q`, `inquiry_type`, `customer_type`, `industry`, `product_category`, `buying_stage`,
`review_status` (`unreviewed`, `approved`, `corrected`, `rejected`), `spam`, `demo`, `min_intent`,
`min_urgency`, `sort` (`id`, `newest`, `intent`, `urgency`), `limit`, `offset`.

## Local HTTP API exposure

`serve` refuses to bind to a non-loopback host (`0.0.0.0`, `::`, a LAN IP) unless a token is configured with
`JEV_SERVER_TOKEN` or `--auth-token`. With a token configured, every request must send
`Authorization: Bearer <token>`. Loopback use without a token is unchanged.

## Real API status

No LLM key (`JEV_LLM_API_KEY`, `XAI_API_KEY`, `OPENAI_API_KEY`) or `TYPESAFE_API_KEY` is configured in the
development environment, so no real model call has been made for these dimensions. The `llm` backend has not been
exercised against a live provider in this pass. TypeSafe is not integrated; official TypeSafe documentation must be
verified before any integration.

## Offline evaluation against human labels

```bash
# labeled file: JSON array, {"items": [...]}, JSONL, or CSV
python3 -m jev evaluate --input path/to/labeled_inquiries.jsonl

# use the latest human review of each stored inquiry as the label
python3 -m jev evaluate --db data/inquiryos.db
```

- Labels are only read, never inferred. Accepted label formats: `"labels": {"inquiry_type": "rfq", ...}`,
  `"human_labels": {...}`, or flat `label_<field>` / `human_<field>` columns. An optional `"input"` object holds
  the inquiry payload. Labelable fields: `inquiry_type`, `customer_type`, `industry`, `product_category`,
  `buying_stage`, `purchase_intent_score`, `urgency_score`, `is_spam`.
- If no usable labels exist, the result is `"evaluated": false`, `"evaluation_status": "未评测"`, `"accuracy": null`,
  and no accuracy numbers.
- With labels, the result reports per-field accuracy, mean dimension accuracy, exact-match rate, mismatches, and
  invalid label rows (with their location). Scores measure agreement with the supplied labels only.
- Store labels: latest review `approved` = the values in effect were confirmed; `corrected` = only the fields the
  reviewer changed; `rejected` and unreviewed inquiries are not labels.
- Records marked `example: true` or demo are counted in `demo_records_scored`; demo-only scores are not real-world accuracy.
- **Real-evaluation gate:** `evaluate` reports `evaluated: true` with `evaluation_status` `已按人工标注计算指标（来源确认和证据文件均为调用方声明，未经独立核实）` (metrics are computed, but the status says the source confirmation and evidence file are caller claims, not independently verified) only when every scored record is a row that
  `labeling-check` accepts as a real desensitized RFQ row (declared `origin: real_desensitized`, confirmed desensitized,
  labeler present, no demo/example/synthetic marker, no residual identifiers, and so on), and a named person confirms the
  source: `evaluate --input labels.json --confirm-real-source --confirmed-by <name> --confirmation-ref <reference>`.
  A self-declared `origin: real_desensitized` alone is not enough. `evaluate` now also reads the labeling-spec
  `{"records": [...]}` file format. Otherwise the status stays `未评测`, the reasons are listed in
  `real_evaluation_blockers`, and the agreement figures are reported separately under `demo_consistency`
  (`is_real_evaluation: false`).
- `evaluate --db` never reports a real evaluation: store reviews carry no labeling-spec origin, desensitization, or labeler
  metadata, so their source cannot be confirmed through `labeling-check`. It reports `demo_consistency` only.
- When a real evaluation is allowed, `classification_metrics` gives per-class precision, recall, and false-positive counts
  for the categorical fields (`inquiry_type`, `customer_type`, `industry`, `product_category`, `buying_stage`, `is_spam`).
  Ordinal scores are listed under `not_computed` with the reason. Otherwise `classification_metrics` is `null` and
  `classification_metrics_note` explains why.
- There are still no real customer RFQs or real labeled sets, so the evaluation status remains `未评测`. Jev is not commercially ready.
- The decision envelope still always says `evaluated: false` / `未评测`.

## Configurable categories and custom fields

```bash
python3 -m jev inquiries taxonomy --config my_taxonomy.json --db data/inquiryos.db   # load and apply to all inquiries
python3 -m jev inquiries taxonomy --db data/inquiryos.db                            # show stored config
python3 -m jev inquiries set-taxonomy 1 --set region=asia --set internal_note=call --db data/inquiryos.db
python3 -m jev inquiries show 1 --db data/inquiryos.db                              # includes "taxonomy"
```

The config may add extra values (with keywords) to `inquiry_type`, `customer_type`, `industry`, `product_category`,
or `buying_stage`, and define custom enum or text fields. Configured values are stored separately from the original
Jev prediction, whose fixed output schema is unchanged. Without a config, behavior is exactly as before. Human-set
taxonomy values are kept when the config is re-applied. Invalid configs fail with `TaxonomyConfigError`.
Configured keyword assignments are not evaluated predictions.

On the local web pages (`python3 -m jev serve --db data/inquiryos.db`):

- `/inquiries/taxonomy` shows the stored configuration and lets you replace it by editing the JSON. An invalid
  config is rejected with the error shown on the page, and the stored config is left unchanged.
- Each inquiry detail page `/inquiries/<id>` shows the configured category and custom field values with their
  source, and has a form to set them. Values set here are recorded as `human_review`.
- The inquiry list shows one extra column per configured field. Without a stored config, the pages look as before.
- None of these edits change the original Jev prediction or the review history.

## Import and review input checks

- Attachments of an imported `.eml` are read locally. A file that cannot be read gets a status code and never stops the import.
- EML content without any RFC 5322 header line, or binary content, is rejected instead of being imported as a body.
- Empty pasted inquiries, empty CSV, and CSV/JSON/JSONL files without records fail with a clear error.
- `inquiries import` exits with code 2 when any row is invalid (the invalid rows are still listed in the output).
- A review with status `approved` or `rejected` cannot change classification fields; use `corrected`.
- `reviewer` and `note` must be strings.

## Local storage checks, backups, restore, and audit export

```bash
python3 -m jev inquiries check   --db data/inquiryos.db                 # integrity_check, foreign keys, table counts
python3 -m jev inquiries backup  --db data/inquiryos.db -o backups/inquiryos-2026-12-24.sqlite
python3 -m jev inquiries restore --db data/inquiryos.db -i backups/inquiryos-2026-12-24.sqlite [--force]
python3 -m jev inquiries audit  --db data/inquiryos.db [--id 1] [--format json|jsonl] [-o audit.jsonl]
```

- Backups use the SQLite online backup API, so they are consistent snapshots even in WAL mode, and each backup is
  verified before it is reported. An existing backup file is not replaced unless `--overwrite` is given.
- Restore refuses an invalid or damaged backup. If the target database exists, `--force` is required, and the current
  database is first saved as `<db>.pre-restore-<UTC timestamp>`. Stop `serve` before restoring.
  If `--db` is a symbolic link (including a dangling one), restore refuses with an error and changes neither the
  link nor its target; pass the real database file path instead.
  If the target database file has more than one hard link, restore still succeeds, but only the name given to
  `--db` is replaced. Other hard link names of the same database keep pointing to the old, pre-restore content,
  and later writes through those names do not reach the restored file. In that case the result JSON contains
  `warnings` and `hard_links_before_restore` (link count before restore, and other hard link names found in the
  same directory; names in other directories cannot be listed), and the CLI prints a line starting with
  `WARNING:` to stderr. A normal restore of a file with a single link is unchanged and prints no warning.
- `check`, `backup`, and `restore` never create the database as a side effect; a missing file is an error.
- A database file that is not SQLite, or cannot be written, fails with a JSON `InquiryStoreError` and exit code 2
  on the CLI (no traceback). The local web/API returns HTTP 503 `database_unavailable` instead of dropping the connection.
- The store opens databases with WAL and `synchronous=FULL`.
- `audit` exports the append-only review history (reviewer, status, changed fields, note, UTC time, classification
  version and backend), oldest first.
- Backups are local files only. Nothing in this repository copies backups off the machine.

### Scheduled local backup with retention

```bash
python3 -m jev inquiries backup-scheduled --db data/inquiryos.db --dir backups --keep 7
```

Each run writes one new verified snapshot named `inquiryos-backup-<UTC timestamp>.sqlite` into `--dir`, then
removes the oldest snapshots made by this command until only `--keep` remain (default 7, at least 1). It prints
JSON with the snapshot path, SHA-256, row counts, the snapshots kept, and the snapshots removed.

- The command runs once and exits. It does not install a schedule by itself; call it from cron or a systemd timer.
  Example crontab entry (daily at 02:00, server local time):

  ```cron
  0 2 * * * cd /path/to/jev-decision && python3 -m jev inquiries backup-scheduled --db data/inquiryos.db --dir backups --keep 14 >> logs/backup.log 2>&1
  ```

- Retention only deletes files whose names match `inquiryos-backup-<timestamp>.sqlite`. Other files in the
  directory, including manual `backup` files, are left alone.
- Old snapshots are removed only after the new snapshot is written and verified. If the database is missing or
  fails its integrity check, nothing is written and no old snapshot is removed.
- If another run is already writing to the same directory, the new run stops with an error instead of racing it.
- The backup directory is set to mode 700 and snapshots to 600 where the filesystem supports it. Snapshots
  contain the inquiry data, so treat the directory as sensitive.
- These snapshots are on the same machine. They protect against accidental changes or a damaged database file,
  not against losing the machine or disk. Copying them elsewhere is the operator's responsibility.

## Real RFQ desensitization and labeling

See [`RFQ_LABELING_SPEC.md`](RFQ_LABELING_SPEC.md). `python3 -m jev labeling-check --input <file>` checks a labeling
file and never counts unlabeled, synthetic, demo, example, undeclared-origin, or not-desensitized rows as real
evaluation. It does not write to the labeling file or the database, and its evaluation status is always `未评测`.
No real customer RFQs or real labels exist yet.
