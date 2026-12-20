"""Offline cross-language parity check and end-to-end benchmark.

All backends consume the same bytes and produce the same output layout.
Rust additionally includes process startup and stdin/stdout transfers. No
network, real raster or account credentials are needed.
"""
from __future__ import annotations

import argparse
import math
import platform
import random
import statistics
import struct
import subprocess
import time
from pathlib import Path
from typing import Callable

MAX_CELLS = 64 * 1024 * 1024 // 16
EDGE_CASES = (
    (0.8, 0.2),
    (0.2, 0.8),
    (1.0, 0.0),
    (0.0, 1.0),
    (0.0, 0.0),
    (1.0, -1.0),
    (2.0, -1.0),
    (float("nan"), 0.5),
    (0.5, float("nan")),
    (float("inf"), 0.5),
    (0.5, -float("inf")),
    (float.fromhex("0x1.fffffffffffffp+1023"),) * 2,
    (1e-300, 0.0),
)


def reference_cell(first: float, second: float) -> float:
    if not (math.isfinite(first) and math.isfinite(second)):
        return math.nan
    denominator, numerator = first + second, first - second
    if denominator == 0 or not math.isfinite(denominator) or not math.isfinite(numerator):
        return math.nan
    value = numerator / denominator
    return value if math.isfinite(value) else math.nan


def python_backend(payload: bytes) -> bytes:
    output = bytearray(len(payload) // 2)
    for i, pair in enumerate(struct.iter_unpack("<dd", payload)):
        struct.pack_into("<d", output, i * 8, reference_cell(*pair))
    return bytes(output)


def optional_numpy_backend() -> Callable[[bytes], bytes] | None:
    try:
        import numpy as np
    except ImportError:
        return None

    def run(payload: bytes) -> bytes:
        bands = np.frombuffer(payload, dtype="<f8").reshape(-1, 2)
        first, second = bands[:, 0], bands[:, 1]
        with np.errstate(divide="ignore", invalid="ignore", over="ignore", under="ignore"):
            denominator = first + second
            numerator = first - second
            values = numerator / denominator
            valid = (
                np.isfinite(first)
                & np.isfinite(second)
                & np.isfinite(denominator)
                & np.isfinite(numerator)
                & (denominator != 0)
                & np.isfinite(values)
            )
        return np.where(valid, values, np.nan).astype("<f8", copy=False).tobytes()

    return run


def synthetic_payload(cells: int, seed: int = 1701) -> bytes:
    if not 0 <= cells <= MAX_CELLS:
        raise ValueError(f"cells must be between 0 and {MAX_CELLS}")
    randomizer = random.Random(seed)
    payload = bytearray(cells * 16)
    for i in range(cells):
        if i < len(EDGE_CASES):
            pair = EDGE_CASES[i]
        elif i % 101 == 0:
            pair = math.nan, randomizer.random()
        elif i % 257 == 0:
            pair = 0.0, 0.0
        else:
            pair = randomizer.random(), randomizer.random()
        struct.pack_into("<dd", payload, i * 16, *pair)
    return bytes(payload)


def assert_parity(expected: bytes, actual: bytes) -> None:
    if len(expected) != len(actual):
        raise AssertionError(f"output length mismatch: {len(expected)} != {len(actual)}")
    for index, ((left,), (right,)) in enumerate(
        zip(struct.iter_unpack("<d", expected), struct.iter_unpack("<d", actual))
    ):
        if math.isnan(left) and math.isnan(right):
            continue
        if not (math.isfinite(left) and math.isfinite(right)):
            raise AssertionError(f"non-finite mismatch at cell {index}: {left} vs {right}")
        if not math.isclose(left, right, rel_tol=1e-12, abs_tol=0.0):
            raise AssertionError(f"mismatch at cell {index}: {left} vs {right}")


def rust_backend(binary: Path) -> Callable[[bytes], bytes]:
    command = [str(binary.resolve())]

    def run(payload: bytes) -> bytes:
        return subprocess.run(
            command, input=payload, capture_output=True, check=True, timeout=120
        ).stdout

    return run


def measure(backend: Callable[[bytes], bytes], payload: bytes, repeat: int) -> list[float]:
    backend(payload)  # untimed warmup
    elapsed = []
    for _ in range(repeat):
        start = time.perf_counter_ns()
        backend(payload)
        elapsed.append((time.perf_counter_ns() - start) / 1e6)
    return sorted(elapsed)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rust-binary", type=Path)
    parser.add_argument("--cells", type=int, default=250_000)
    parser.add_argument("--repeat", type=int, default=7)
    parser.add_argument("--parity-only", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.cells <= MAX_CELLS or not 1 <= args.repeat <= 100:
        parser.error(f"cells must be 1..{MAX_CELLS}; repeat must be 1..100")
    if args.rust_binary and not args.rust_binary.is_file():
        parser.error("Rust binary not found: build it with cargo build --release --locked --offline")

    payload = synthetic_payload(args.cells)
    expected = python_backend(payload)
    backends = {"Python stdlib": python_backend}
    numpy_backend = optional_numpy_backend()
    if numpy_backend:
        backends["NumPy"] = numpy_backend
    else:
        print("NumPy absent; optimized baseline not tested.")
    if args.rust_binary:
        backends["Rust CLI"] = rust_backend(args.rust_binary)
        malformed = subprocess.run(
            [str(args.rust_binary.resolve())],
            input=b"broken",
            capture_output=True,
            timeout=10,
        )
        if malformed.returncode == 0 or malformed.stdout:
            raise AssertionError("Rust CLI must reject malformed input without a partial output")
    else:
        print("Rust not tested: compile and supply --rust-binary for parity/performance.")

    print(f"{platform.platform()} | Python {platform.python_version()} | cells={args.cells}, seed=1701")
    for name, backend in backends.items():
        assert_parity(expected, backend(payload))
        assert_parity(b"", backend(b""))
        print(f"{name}: parity OK ({args.cells} cells including seeded edge cases)")
        if not args.parity_only:
            samples = measure(backend, payload, args.repeat)
            p50 = statistics.median(samples)
            p95 = samples[math.ceil(0.95 * len(samples)) - 1]
            print(f"  p50={p50:.3f} ms; p95={p95:.3f} ms; throughput={args.cells / p50 * 1000:,.0f} cells/s")


if __name__ == "__main__":
    main()
