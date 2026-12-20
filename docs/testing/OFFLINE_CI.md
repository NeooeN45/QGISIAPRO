# Offline CI and release checks

The default pull-request workflow has four independent jobs: frontend
(typecheck / Vitest / build), backend (syntax, existing security tests and
qualified spatial tests), MCP/evals (mocked legacy bridge tests, actual local
stdio protocol, offline evaluation), and source-based ZIP artifact checks. Lint is
still advisory pending cleanup of legacy findings.

## Dependencies: offline gate vs full runtime

CI installs only `requirements-ci.txt` (pytest and Ruff). The full runtime
pins in `requirements.txt` and `requirements-dev.txt` are left untouched:
provider SDKs are unnecessary for the qualified offline suites, and their
availability must not prevent routine security, spatial, or ZIP tests from
running. Before a live provider/desktop integration, install the full runtime
in its own environment and verify provider compatibility independently.

## Reproduce the spatial CI gate

From the repository root, using a Python version supported by the project:

```bash
python -m pip install -r requirements-ci.txt
python scripts/run_offline_tests.py
python scripts/check_release_versions.py --strict-npm
```

The runner uses an explicit allowlist of locally qualified test modules for
geometry, spatial indices, terrain, styling, STAC metadata, plans and other
pure helpers. No QGIS GUI, external dataset, LLM provider or API key is needed.
Add further tests only after checking determinism and dependencies.

The release checker validates the canonical `VERSION`, QGIS metadata and
npm manifest/lock consistency. Two-component plugin versions and equivalent
three-component npm versions are normalized. The checker supports advisory
mode for older workstreams, but the integration branch has synchronized its
versions and uses the following hard gate:

```bash
python scripts/check_release_versions.py --strict-npm
```

This gate accepts stable release versions (x.y or x.y.z); prerelease conventions
are not defined by this check.

## MCP and evaluation gate (isolated environment)

The MCP/evals job uses Python 3.12 and `requirements-mcp-ci.txt` in a separate
environment to avoid changing the desktop plugin's dependencies. It requires
the MCP SDK, runs legacy bridge tests using mocks, and validates actual local
stdio listing, calls and rejection of unsupported headless operations.

```bash
python -m pip install -r requirements-mcp-ci.txt
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -p pytest_asyncio.plugin -q \
  tests/test_mcp_server.py tests/test_mcp_headless.py tests/test_gsie_spatial_eval.py
python evals/gsie_spatial/run.py run --mode oracle-smoke --fail-under 1
python evals/gsie_spatial/run.py run --mode intent-baseline --fail-under 0.66
```

The 100% oracle score verifies the scorer only; the intent floor is a
non-regression check against 12/18 known parser matches, not a validated
AI or GIS quality claim. No API credentials, QGIS process, remote endpoint or
paid provider is needed for these gates.

## Integration tests deliberately excluded from the default CI gate

Do not blindly run `pytest tests` for routine CI. The directory includes
local bridge/server tests and live provider tests under `tests/manual`, in
addition to deterministic unit tests. Execute them individually only when
their runtime, credentials, permissions, datasets, and potential costs have
been reviewed.

The QGIS desktop smoke scripts require a real compatible QGIS installation.
They are **not** replaced by the offline suite. Record a real installation,
upgrade, and desktop smoke result separately before claiming release
compatibility.

## Artifact checks

CI retains the existing reproducible ZIP build, checks source provenance,
tests the extracted archive and publishes the checksum. The artifact's
build checks do not substitute for actual QGIS installation or execution.

