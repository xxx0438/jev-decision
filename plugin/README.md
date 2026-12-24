# Jev / InquiryOS Local MCP Plugin

This directory contains the local plugin launcher, manifest, and MCP client configuration for calling Jev and InquiryOS from MCP-compatible hosts (such as Cursor, Claude Desktop, or custom Python agents).

> **Status**: This plugin lives in this repository only and is **not** published to any external marketplace. Jev is **not** commercially ready. The license is **Personal Use, Noncommercial** (see [`../LICENSE`](../LICENSE)).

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

In the client, ask it to list the Jev tools, then call `jev_list_inquiries`. You should see these six tools: `jev_decide`, `jev_classify_inquiry`, `jev_list_inquiries`, `jev_get_inquiry`, `jev_import_inquiry`, `jev_list_schemas`.

## Exposed MCP Tools

| Tool | Purpose |
| :--- | :--- |
| `jev_decide` | Run any Jev structured decision scenario and return the v1 JSON envelope |
| `jev_classify_inquiry` | Classify an industrial inquiry across all InquiryOS dimensions |
| `jev_list_inquiries` | Search and filter inquiries in the local InquiryOS SQLite store |
| `jev_get_inquiry` | Get one inquiry with original predictions and human review history stored append-only (trigger-enforced, not cryptographic; can be bypassed by someone who can edit the database file) |
| `jev_import_inquiry` | Safely import paste / EML / CSV inquiry text into the local SQLite store |
| `jev_list_schemas` | Inspect Jev envelope and scenario schemas |

## Operator access control

If an operators file is configured (`JEV_OPERATORS_FILE` in the server environment), `jev_import_inquiry` requires `JEV_OPERATOR_NAME` and `JEV_OPERATOR_TOKEN` for an admin or reviewer, and writes the result to `<database>.access-audit.jsonl`. If no operators file is configured, any local client that can start the stdio server can import.

## Safety & Confidence Notes

- Runs over **stdio only** (binds no network port).
- Does **not** connect or write to HubSpot and does **not** send email.
- For `inquiry_classification`, the default numeric `confidence` is `0.84`, derived from 10,000 synthetic simulation runs (`seed=20261224`, `50,519/60,000 = 0.8420`). It is **not** real-world accuracy and **not** a calibrated model probability (`probabilities_available` remains `false`).
- Not published to any external marketplace and not offered as a hosted service.
