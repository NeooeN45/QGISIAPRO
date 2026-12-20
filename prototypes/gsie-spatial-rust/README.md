# GSIE Spatial — Rust normalized-difference experiment

**Status: isolated proof of concept, not a production replacement.** The QGIS
plugin and existing Python code remain unchanged.

## Why this kernel?

`QGISIA2/spectral_indices.py` already defines normalized-difference formulas
(NDVI, NDWI, NBR, NDMI, etc.) as QGIS raster-calculator expressions. Their
arithmetic is a useful candidate for a standalone, headless, testable kernel.
A larger real raster stack may be dominated by I/O, reprojection, GDAL or NumPy
rather than arithmetic; this experiment must not claim to outperform them
without measurement.

### Contract

- A caller supplies aligned, scaled band samples as consecutive pairs of
  little-endian IEEE-754 64-bit floats (first, second).
- The kernel calculates `(first - second) / (first + second)`. Example:
  NDVI uses NIR then RED; NBR uses NIR then SWIR; McFeeters NDWI uses GREEN then
  NIR. No automatic band selection.
- The caller converts source NoData sentinels to NaN and handles masks, CRS,
  grid alignment/resampling and reflectance scale/offset before invoking the
  kernel. Non-finite inputs, zero denominator and non-finite arithmetic yield
  NaN. No clipping and no arbitrary near-zero denominator threshold.
- Output is one little-endian f64 (NaN for NoData) per input pair, in input
  order. Empty input is valid. Truncated input or input exceeding 64 MiB
  (4,194,304 samples) is rejected with a nonzero exit status and no partial
  binary output. For larger scenes process bounded tiles.
- No GDAL, PyQGIS, NumPy bindings, remote calls, API credentials or unsafe Rust
  code. This is intentionally a small numerical protocol, not a raster file
  reader or a general-purpose MCP service.

### Run locally

Requires Rust 1.75+ and Python 3.10+; optional NumPy for the optimized comparison.
From this directory (Windows: append `.exe` to the binary path):

```bash
cargo test --locked --offline
cargo build --release --locked --offline
python -m unittest -v
python benchmark.py --rust-binary target/release/gsie-spatial-rust-poc --cells 250000 --repeat 20
python benchmark.py --rust-binary target/release/gsie-spatial-rust-poc --cells 1000000 --repeat 20
```

With only Python available, omit the Rust binary argument to establish the
Python and optional NumPy baselines. This **does not** validate Rust. Use
`--parity-only` for correctness without collecting timing statistics.

### Evidence and fair comparison

Synthetic generator seed 1701 includes zero denominator, NaN, infinity, large
values, small nonzero values and negative samples. The harness compares all
individual values against a reference, requiring matching NaN positions and
relative tolerance 1e-12 (no absolute tolerance). It checks that malformed
input is rejected, and empty input remains valid.

Benchmarks reuse one binary payload generated outside the timer; timed work
includes decoding, calculation and encoding in every backend, plus process
launch and pipes for Rust. There is one untimed warmup, then p50 median, p95
nearest-rank and median throughput; no gross claim based on a single run.
Use `--repeat 20` or more for a useful p95. Measure CPU architecture, OS,
toolchain version, Python/NumPy versions and peak memory when investigating
deployment. Memory and total raster file processing are not measured here.

Initial baseline on the development container (Python 3.12.16 and NumPy 2.3.5,
250,000 cells, 7 runs, one warmup, Linux x86_64):

| Backend | p50 | p95 |
|---|---:|---:|
| Python standard library | 69.436 ms | 72.913 ms |
| NumPy | 3.193 ms | 4.016 ms |
| Rust | Not available locally | Not available locally |

The local Python suite passed eight tests, and the sample output from the two
available backends matched. The initial result is an illustrative smoke
measurement of synthetic arrays only; hardware variance and process overhead
preclude external performance claims. A separate Rust-capable GitHub Actions runner completed the 6 Rust tests and
release build on Rust 1.100.1, and cross-language parity for 250,000 and
1,000,000 cells. Its initial smoke measurement (7 runs, 250,000 cells, Python
3.14.4, Linux x86_64) was:

| Backend | p50 | p95 |
|---|---:|---:|
| Python standard library | 92.858 ms | 93.131 ms |
| Rust CLI | 7.897 ms | 7.993 ms |

This is a roughly 11.8x difference **against Python loops on this synthetic
workload**. NumPy was not available on that runner and its local results above
are not comparable across different hardware. A separate optional CI job now
installs the pinned NumPy baseline and runs a same-runner three-way comparison
with 20 repetitions per payload size. It does not gate the offline core tests.
The [first Rust CI run](https://github.com/NeooeN45/QGISIAPRO/actions/runs/50614943634)
contains the test and timing logs.

### Go/no-go before integration

1. Compile and test in a clean Rust environment with the locked configuration.
2. Run cross-language parity on at least 250,000 and 1,000,000 cells.
3. Benchmark the optimized comparison (NumPy, not just Python loops) at
   realistic tile sizes in repeated runs on the target hardware.
4. Compare a representative georeferenced raster against the current
   QGIS/GDAL workflow, including NoData, alignment, scale/offset, precision,
   peak memory, install footprint and overall elapsed time.
5. Define an integration threshold based on measurable performance and
   maintenance cost. Consider PyO3/maturin bindings only if the CLI boundary
   is too expensive. Keep the existing backend if the result is inconclusive.

Do not replace a production tool until correctness and operating constraints
are established; the experiment introduces no API cost or runtime dependency
into the QGIS plugin.
