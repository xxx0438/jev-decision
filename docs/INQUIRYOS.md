# InquiryOS inside Jev — Phase 0 notes and Phase 1 status

InquiryOS is Jev. It lives in this repository (`xxx0438/jev-decision`) only; there is no separate InquiryOS project.
InquiryOS uses Jev as the structured decision engine for industrial inquiry classification.

## Phase 0: architecture notes

- **Decision engine**: `jev/` (standard library only). Existing scenarios stay unchanged. New scenario
  `inquiry_classification` returns the InquiryOS dimensions.
- **Store**: `jev/inquiry_store.py`, SQLite via `sqlite3`.
  - `inquiries`: one row per imported record, with the original input payload kept as JSON, source file/location,
    and `is_demo` / `demo_label`. Duplicate imports are skipped by a SHA-256 hash of the payload.
  - `classifications`: append-only. Each import stores the full original output envelope of both
    `inquiry_triage` and `inquiry_classification`, with backend, mode, model and version. A re-run adds a new
    version and keeps the old ones.
  - Human review history, configurable taxonomies and CRM sync are not built yet.
- **Interfaces**: CLI `python3 -m jev inquiries ...`, and read-only browse pages / JSON endpoints on the local
  stdlib server (`jev/inquiry_web.py`). The FastAPI Stage 0 skeleton in `app/` is unchanged and still only has `/api/v1/health`.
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
| `product_category` | `cnc_machinery`, `industrial_machinery`, `spare_parts`, `tools`, `industrial_automation`, `electrical_equipment`, `other`, `unknown` |
| `buying_stage` | `early_research`, `comparing_suppliers`, `requesting_quotation`, `negotiation`, `ready_to_order`, `existing_order`, `after_sales`, `unknown` |
| `purchase_intent_score` | integer 1–5 (rule score, not a probability) |
| `urgency_score` | integer 1–5 (rule score, not a probability) |
| `is_spam` | boolean |
| `probabilities_available` | always `false` for current backends; no backend exposes class probabilities |
| `triage_inquiry_type`, `triage_next_branch`, `triage_priority` | the original `inquiry_triage` result, kept alongside |

Rules: English and Chinese keywords are supported. A dimension the text does not support is `unknown`; missing RFQ
facts are not invented. The envelope `confidence` for this scenario is a fixed neutral `0.5` placeholder required by
the envelope schema; it is not a model probability, which is why `probabilities_available` is `false` and
`PROBABILITIES_UNAVAILABLE` is returned. `evaluated` stays `false` (未评测).

```bash
python3 -m jev decide inquiry_classification --input examples/inputs/inquiry_classification_01_zh_rfq.json
python3 -m jev batch --scenario inquiry_classification --input examples/inputs/inquiry_triage_batch.csv --output /tmp/cls.jsonl
```

## Phase 1: database, import, listing, details, search, filters, demo data

```bash
# 100 labeled fictional demo inquiries (DEMO / 虚构演示数据, example.com senders)
python3 -m jev inquiries load-demo --db data/inquiryos.db

# or import your own JSON / JSONL / CSV (same column mapping as batch)
python3 -m jev inquiries import --input examples/demo/inquiryos_demo_100.json --db data/inquiryos.db

python3 -m jev inquiries summary --db data/inquiryos.db
python3 -m jev inquiries list --db data/inquiryos.db --inquiry-type rfq --min-intent 4
python3 -m jev inquiries list --db data/inquiryos.db --q 订单 --sort urgency
python3 -m jev inquiries show 1 --db data/inquiryos.db

# browse in a browser (localhost only by default)
python3 -m jev serve --db data/inquiryos.db
# http://127.0.0.1:8765/inquiries            list + search + filters
# http://127.0.0.1:8765/inquiries/1          detail with original Jev outputs
# GET /api/inquiries?...  and  GET /api/inquiries/<id>
```

List filters: `q`, `inquiry_type`, `customer_type`, `industry`, `product_category`, `buying_stage`, `spam`,
`demo`, `min_intent`, `min_urgency`, `sort` (`id`, `newest`, `intent`, `urgency`), `limit`, `offset`.

Acceptance check (import 100 sample inquiries and browse them): `tests/test_inquiry_store.py` imports the 100
labeled demo records, lists all 100, filters, searches in Chinese, opens a detail page, and checks the browse
pages and JSON API over HTTP.

## Local HTTP API exposure

`serve` refuses to bind to a non-loopback host (`0.0.0.0`, `::`, a LAN IP) unless a token is configured with
`JEV_SERVER_TOKEN` or `--auth-token`. With a token configured, every request must send
`Authorization: Bearer <token>`. Loopback use without a token is unchanged.

## Real API status

No LLM key (`JEV_LLM_API_KEY`, `XAI_API_KEY`, `OPENAI_API_KEY`) or `TYPESAFE_API_KEY` is configured in the
development environment, so no real model call has been made for these dimensions. The `llm` backend has not been
exercised against a live provider in this pass. TypeSafe is not integrated; official TypeSafe documentation must be
verified before any integration.
