# GSIE Spatial — local MCP headless profile

The existing MCP server remains available with its original server name,
tool identifiers and HTTP bridge behaviour. This is an independent,
opt-in, local runtime profile; it does not depend on an external marketplace.

## Run locally

From the repository root, install the optional MCP SDK in a virtual
environment (Python 3.11+ recommended; tested here with Python 3.12 and
MCP SDK 1.29.0), then launch the client/server over stdio.

```sh
python -m pip install mcp
QGISIA_MCP_MODE=headless python -m QGISIA2.mcp_server
```

PowerShell: `$env:QGISIA_MCP_MODE = "headless"` before running the module.
Use UTF-8 terminal settings. A compatible MCP client should start the module
as a child process from the checkout root and set the environment variable
`QGISIA_MCP_MODE=headless`. No QGIS, HTTP bridge, LLM or API key is required.

The default (environment variable unset, or explicitly `bridge`) keeps the
existing tool catalogue and requires the authenticated local QGIS bridge.
Invalid modes fail on startup rather than silently reverting to bridge mode.

## Effective tool catalogue

| Tool | Inputs | Outputs and limitations |
|---|---|---|
| `predictTrend` | 2–10,000 ordered numeric `[t,value]` tuples; optional integer horizon 0–365 | Linear trend, coefficient of determination, projected values and threshold-based classification. Extrapolation, not a validated environmental forecast. |
| `parseVoiceIntent` | Text length 1–4,096 | A proposed action and parameters inferred by keyword rules; no GIS action is executed. |

Other tools are not listed in this profile. A direct attempt to call them
fails with an MCP error before HTTP access. The two tools use the existing
pure Python native implementations with a denied network callback.
Results are JSON `{"ok":true,"result":...}` in MCP text content.

Example:

```json
{"name":"predictTrend","arguments":{"points":[[0,0.2],[1,0.3],[2,0.4]],"horizon":2}}
```

The time coordinate must be strictly increasing and finite, with both time
and value in [-10^12,10^12]. Forecast steps are one unit on the supplied
time axis; the caller must choose the unit and understand the assumptions.

## Local test

```sh
python tests/test_mcp_headless.py -v
```

The tests cover catalogue compatibility, network-denied execution, input
bounds, unsupported tool rejection and actual MCP stdio tools/list and
tools/call (the protocol test is skipped if the optional SDK is missing).

## Scope and next steps

- The new profile does not expose a remote server or modify desktop security.
- Other existing native tools need explicit review of side effects, schema,
  licensing and data provenance before adding them to the headless allowlist.
- A production remote service is a separate architecture effort; do not
  expose the desktop QGIS bridge on a public interface.
- No assertion of marketplace compatibility is made by this profile.
