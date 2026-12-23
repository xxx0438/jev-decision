# Jev / InquiryOS Local MCP Plugin

This directory contains the local plugin manifest and MCP client configuration snippet for calling Jev and InquiryOS from MCP-compatible hosts (such as Cursor, Claude Desktop, or custom Python agents).

> **Note**: This plugin package lives in this repository only and is **not** published to any external marketplace.

## Requirements

- Python 3.10+ (standard library only; no `pip install` required for the MCP server)
- A local clone of `https://github.com/xxx0438/jev-decision`

## Exact start command

```bash
python3 -m jev mcp --db data/inquiryos.db
```

(Or `python3 -m jev.mcp_server --db data/inquiryos.db`.)

## MCP Client Configuration (Cursor / Claude Desktop)

Copy `plugin/mcp.json` into your client's MCP configuration (for example `.cursor/mcp.json` or `claude_desktop_config.json`) and replace `/path/to/jev-decision` with your local clone path:

```json
{
  "mcpServers": {
    "jev-inquiryos": {
      "command": "python3",
      "args": ["-m", "jev", "mcp", "--db", "data/inquiryos.db"],
      "cwd": "/path/to/jev-decision",
      "env": {
        "JEV_DB_PATH": "data/inquiryos.db"
      }
    }
  }
}
```

## Exposed MCP Tools

| Tool | Purpose |
| :--- | :--- |
| `jev_decide` | Run any Jev structured decision scenario and return the v1 JSON envelope |
| `jev_classify_inquiry` | Classify an industrial inquiry across all InquiryOS dimensions |
| `jev_list_inquiries` | Search and filter inquiries in the local InquiryOS SQLite store |
| `jev_get_inquiry` | Get one inquiry with original predictions and human review history stored append-only (trigger-enforced, not cryptographic; can be bypassed by someone who can edit the database file) |
| `jev_import_inquiry` | Safely import paste / EML / CSV inquiry text into the local SQLite store |
| `jev_list_schemas` | Inspect Jev envelope and scenario schemas |

## Safety & Confidence Notes

- Runs over **stdio only** (binds no network port).
- Does **not** connect or write to HubSpot and does **not** send email.
- For `inquiry_classification`, the default numeric `confidence` is `0.84`, derived from 10,000 synthetic simulation runs (`seed=20261224`, `50,519/60,000 = 0.8420`). It is **not** real-world accuracy and **not** a calibrated model probability (`probabilities_available` remains `false`).
