# GSIE Spatial — integration baseline

This development branch combines five independent, draft workstreams sharing
the same Git base, `4f9330cd2ab7b9b3c81bd539a1b1b217954f92aa`.

| Draft PR | Source head | Scope |
|---|---|---|
| #3 | `d6218276ff4003ab855d5b74daa650685790c9d2` | Optional local headless MCP |
| #4 | `3761bc0f3e0b557ee742e337eee38bc4e717e7c2` | Deterministic spatial CI, release consistency |
| #5 | `7f86c45d7dd7a10c0f65528f0526d0b31d7aa4b8` | Isolated Rust raster experiment and benchmark |
| #6 | `9dc6c6c07be14ec1a9bbe1a09eb6d3e8b35d9ed4` | Bilingual offline evaluation and budget planner |
| #7 | `a36086f18214de32df44d04af9867bae77fb1104` | Reversible identity, documentation and npm version alignment |

The integration commit combines 49 distinct changed paths by their exact
source Git blobs and records all five PR heads as additional Git parents,
with the common main commit as first parent. A subsequent integration
commit adds the isolated MCP/evaluation CI job and strict version check,
and updates the accompanying test documentation. No subsequent frontend
feature changes are part of integration itself.

The Rust prototype remains experimental and separate from the plugin runtime.
The benchmark found that process-based Rust beat non-vectorized Python but
not the tested optimized NumPy baseline. No acceleration or replacement of
production QGIS/GDAL processing is claimed.

This is not a production release: a full QGIS installation and upgrade test,
agent/tool safety review, live evaluation with separate authorization and
cost limits, and platform-specific publication review remain independent
requirements. No marketplace submission, remote bridge, API expense or
release is triggered from this branch.
