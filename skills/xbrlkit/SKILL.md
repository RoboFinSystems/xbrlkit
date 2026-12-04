---
name: xbrlkit
description: >-
  Orientation for the xbrlkit MCP server: a free, local server that loads one
  XBRL or SEC filing at a time and answers from the filing itself, with no
  account and no index behind it. Use whenever "xbrlkit" is mentioned, or the
  user wants to read a 10-K, 10-Q, 20-F, 8-K, an ESEF or IFRS report, or a
  local XBRL file with an assistant: to connect the server when it is missing,
  choose what to load, and pick the tool that answers the question. For a
  results filing from India's National Stock Exchange use the nse-filings
  skill; to compare margins with a public peer use margin-vs-public-peer; to
  turn a PDF or a workbook into a report use author-report; for a
  government's annual comprehensive financial report use acfr.
metadata:
  lane: use
  requires: "xbrlkit"
  source: https://github.com/RoboFinSystems/xbrlkit
---

# xbrlkit

xbrlkit reads XBRL filings on the user's own machine. Its MCP server holds the
filings it is asked to load, in memory, and every answer is read from the
filing. There is no account, no shared graph and nothing to search across: for
questions over many companies or many years, the
[RoboSystems SEC repository](https://robosystems.ai/docs/guides/sec-filings) is
the tool, not this one.

## If the server is not connected

Look for tools named `load_filing`, `describe_filing` and `fact_grid`. If they
are missing, tell the user to add the server to their MCP client. It needs
[uv](https://docs.astral.sh/uv/) installed and nothing else:

```json
{
  "mcpServers": {
    "xbrlkit": {
      "command": "uvx",
      "args": ["--from", "xbrlkit[mcp]@latest", "xbrlkit", "serve", "--transport", "stdio"],
      "env": { "SEC_GOV_USER_AGENT": "Your Name you@example.com" }
    }
  }
}
```

`SEC_GOV_USER_AGENT` is the name and email the SEC asks every automated client
to declare. Ask the user for theirs; never invent one. A client that takes a
URL instead can run `uvx --from "xbrlkit[mcp]@latest" xbrlkit serve` and connect
to `http://127.0.0.1:8765/mcp`.

## How to work

The server's own instructions and tool descriptions say how each tool behaves.
Read them when you connect and follow them over anything here. The order that
keeps answers right:

1. **`list_filings`** to see what is loaded.
2. **`load_filing`** for what is not. It takes a ticker (`NVDA`, `NVDA 10-Q`),
   an EDGAR `cik:accession`, a URL, a local file or folder, or `lei:<LEI>` for
   a filer outside the SEC.
3. **`describe_filing` before anything else** on a filing you have not looked
   at. It gives the period keys, the statement and note names, and the axes.
   Never guess a concept name or a period key.
4. Then the tool for the question:

| The user wants | Tool |
|---|---|
| A number: "what was revenue" | `resolve_element` for the filer's own concept, then `fact_grid` |
| A statement as filed | `statement` |
| What adds up to a total | `calculation` |
| What a note or disclosure says | `disclosures` to find the block, then `information_block` |
| Wording anywhere in the filing | `search_text`, then `read_text` from the hit |
| An 8-K earnings release, or an exhibit | `documents`, then `read_document` |
| An ownership form, 13F or N-PORT | `records` |

## What to tell the user

- **Cite the concept and the period** for every figure, and say when the filer
  used its own extension concept.
- **Report what the load dropped.** A load receipt's `parse_report` lists facts
  it could not keep. Say so when it is not empty.
- **Show the filing when asked.** `view_filing` opens a loaded filing as a
  rendered report in the user's browser, served from their own machine.
- **A refusal is an instruction.** When a load is refused, the message says what
  to do next. Do that, or tell the user what it asks of them.
