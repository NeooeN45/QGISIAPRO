# Contributing to GSIE Spatial

Report a reproducible problem or propose an improvement in the issue tracker. Include version, OS, QGIS/Python version if relevant, expected versus actual result, and a minimal shareable example. Remove personal data and credentials. Respect dataset licenses.

## Development

Use a feature/fix branch and open a reviewable PR. For front-end changes: npm ci, npm run lint, npm run test, npm run build. For Python changes: install the appropriate dev dependencies and run the affected deterministic pytest modules. Live API or QGIS tests need explicit configuration; do not run paid tests without authorization.

For GIS algorithms, include the CRS, units, expected numerical result/tolerance, geometry or NoData edge cases and provenance. Do not infer metrics in degrees as meters. Include benchmark methodology before making performance claims.

Keep the desktop bridge local/authenticated and preserve existing technical identifiers during migration. Do not commit .env files, API keys, proprietary data or generated caches. Discuss a new dependency or protocol break before merging it.

Security issues: follow SECURITY.md rather than posting sensitive details publicly.
