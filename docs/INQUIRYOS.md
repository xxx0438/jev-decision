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
  - Configurable taxonomies, RFQ extraction/engineering review, and CRM sync are not built yet.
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
| `product_category` | `cnc_machinery`, `industrial_machinery`, `spare_parts`, `tools`, `industrial_automation`, `electrical_equipment`, `other`, `unknown` |
| `buying_stage` | `early_research`, `comparing_suppliers`, `requesting_quotation`, `negotiation`, `ready_to_order`, `existing_order`, `after_sales`, `unknown` |
| `purchase_intent_score` | integer 1–5 (rule score, not a probability) |
| `urgency_score` | integer 1–5 (rule score, not a probability) |
| `is_spam` | boolean |
| `probabilities_available` | always `false` for current backends; no backend exposes class probabilities |
| `triage_inquiry_type`, `triage_next_branch`, `triage_priority` | the original `inquiry_triage` result, kept alongside |

Rules: English and Chinese keywords are supported. A dimension the text does not support is `unknown`; missing RFQ
facts are not invented.

## Default confidence from 10,000-run synthetic simulation

The envelope `confidence` for `inquiry_classification` (offline `heuristic` backend) uses a default numeric value
of **`0.84`**, derived from a reproducible 10,000-run synthetic simulation (`jev/simulation.py`):

- **Command**: `python3 -m jev simulate --count 10000 --seed 20261224`
- **Seed**: `20261224`
- **Dataset**: 10,000 synthetic English (4,912) and Chinese (5,088) inquiries with generator-assigned intended labels
  (clearly labeled `SIMULATION / DEMO`, `@example.com` senders, not real customer data).
- **Scoring rule**: exact match rate averaged across all 6 generator-labeled dimensions
  (`inquiry_type`, `customer_type`, `industry`, `product_category`, `buying_stage`, `is_spam`)
  over `10,000 × 6 = 60,000` total dimension predictions.
- **Measured result**:
  - `mean_dimension_accuracy`: **`0.8420`** (`50,519 / 60,000`) -> envelope default **`0.84`**
  - `exact_all_dimensions_match_rate`: `0.3816` (all 6 dimensions matched simultaneously)
  - Per dimension: `inquiry_type` `0.8977`, `customer_type` `0.7415`, `industry` `0.8094`,
    `product_category` `0.7979`, `buying_stage` `0.8054`, `is_spam` `1.0000`
  - By language: EN `0.8333` (`inquiry_type` `0.9123`), ZH `0.8504` (`inquiry_type` `0.8836`)

**Important**: This `0.84` is a **synthetic simulation default** — it is **not** real-world accuracy and **not** a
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
