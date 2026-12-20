# GSIE Spatial

**Geospatial Intelligence & Automation for QGIS and the Quintessences ecosystem.**

[Français](README.fr.md) · [Documentation](docs/README.md) · [GSIE integration](GSIE_INTEGRATION.md) · [Migration plan](docs/product/GSIE_SPATIAL_MIGRATION.md)

[![CI](https://github.com/NeooeN45/QGISIAPRO/actions/workflows/ci.yml/badge.svg)](https://github.com/NeooeN45/QGISIAPRO/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

GSIE Spatial is the new product identity for QGISIAPRO (formerly marketed as GeoSylva AI). It is a general-purpose geospatial tool, not the separate GeoSylva forestry application. It integrates with [Quintessences](https://github.com/NeooeN45/Quintessences), developed by Horizon Origin.

## What exists today

- QGIS desktop adapter with a React/TypeScript interface for natural-language GIS assistance.
- Tool-based layer operations, reprojection, styling, raster analysis, reports and map layouts.
- Multi-model Python gateway and configurable providers; actual availability depends on the selected provider and configuration.
- Data integrations for geocoding, terrain/weather, satellite imagery via STAC, and French official sources.
- A local, authenticated QGIS bridge and an MCP server for QGIS-aware clients. The desktop bridge is **not** an internet-facing service.

Some operations require a running QGIS session, network access or the user's own provider credentials. Current release version: `3.10`. The ongoing refactor, standalone features and Rust experiments should not be confused with released capabilities.

## Quickstart

### QGIS plugin

Install a verified release ZIP using QGIS's extension manager (Install from ZIP); enable the extension identified as `QGISIA2`. Configure your model provider if needed. If no verified ZIP is available for your version, follow the developer workflow and build a package; do not install an unverified archive.

[Installation guide (FR)](docs/guides/PLUGIN_INSTALLATION.md) · [Releases](https://github.com/NeooeN45/QGISIAPRO/releases)

### Development

```bash
git clone https://github.com/NeooeN45/QGISIAPRO.git
cd QGISIAPRO
npm ci
npm run dev
npm run lint
npm run test
npm run build
```

The Vite build targets `QGISIA2/web/`. Full integration requires the supported Python/QGIS environment; a front-end dev server alone does not provide QGIS functionality. For reproducible packaging see `scripts/build_release.py` and its tests. Rebuild and verify the tracked web assets before creating a release artifact.

### MCP (existing desktop bridge)

```bash
python -m QGISIA2.mcp_server
```

Configure the client and the authenticated QGIS bridge using the existing [MCP guide](docs/architecture/MCP_SERVER.md). These commands are not an independent hosted service and cannot be assumed to run without the appropriate environment.

## Architecture

React / TypeScript UI → Python agent gateway / typed tools → QGIS adapter or data integrations.

QGISIA2 remains the technical plugin/package identifier. Compatibility of the on-disk installation, stored settings and tool identifiers is part of the migration contract. A Rust core is a separate, benchmark-driven workstream, not a prerequisite for the existing plugin.

## Quality and safety

Run the deterministic unit tests with the dependencies in `requirements-dev.txt`. QGIS smoke tests and live provider tests require their own environments; live requests are opt-in and may cost money.

The local bridge must stay local and authenticated. Treat generated commands, data and provider outputs as untrusted. Do not send API keys or personal datasets in bug reports. See [security documentation](docs/security/THREAT_MODEL.md) and [SECURITY.md](SECURITY.md).

## Contribute

See [CONTRIBUTING.md](CONTRIBUTING.md), [issues](https://github.com/NeooeN45/QGISIAPRO/issues) and the [current refactor plan](https://github.com/NeooeN45/QGISIAPRO/issues/2). The project welcomes reproducible examples, GIS datasets with appropriate licensing, and regression tests.

The repository retains its existing [MIT license](LICENSE).
