# External MCP servers (placeholder)

> **Status**: coming in ST5. This document is a placeholder.

The base skeleton does not vendor or wire external MCP servers. Projects that
need MCP integrations (web search, code intelligence, browser automation,
etc.) should:

1. Declare them in a repo-scoped `.mcp.json` (Claude MCP format) at project
   root.
2. Document install/setup per server in this file.
3. Ensure agents that depend on MCP tools gracefully degrade when the server
   is absent (the base skeleton's agents do not depend on any external MCP).

## Candidate servers (examples, not vendored)

- **web-search** — exa / brave / tavily search
- **code-intelligence** — GitNexus (vendored in ST2)
- **browser** — chrome-devtools / playwright
- **docs** — context7

Each project chooses its own set; the skeleton stays MCP-agnostic.
