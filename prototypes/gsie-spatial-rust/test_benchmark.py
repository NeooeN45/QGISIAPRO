"""Test the independent reference, byte protocol and optional vectorized baseline."""
import math
import struct
import unittest

from benchmark import (
    EDGE_CASES,
    MAX_CELLS,
    assert_parity,
    optional_numpy_backend,
    python_backend,
    reference_cell,
    synthetic_payload,
)


class ReferenceTests(unittest.TestCase):
    def test_examples(self):
        self.assertAlmostEqual(reference_cell(0.8, 0.2), 0.6)
        self.assertAlmostEqual(reference_cell(0.2, 0.8), -0.6)
        self.assertEqual(reference_cell(2.0, -1.0), 3.0)

    def test_missing_and_invalid(self):
        for first, second in EDGE_CASES[4:6] + EDGE_CASES[7:12]:
            with self.subTest(first=first, second=second):
                self.assertTrue(math.isnan(reference_cell(first, second)))

    def test_tiny_denominator(self):
        self.assertEqual(reference_cell(1e-300, 0.0), 1.0)

    def test_payload_deterministic(self):
        self.assertEqual(synthetic_payload(500), synthetic_payload(500))
        self.assertEqual(len(synthetic_payload(500)), 8000)
        self.assertEqual(len(python_backend(synthetic_payload(500))), 4000)

    def test_size_limits(self):
        for cells in (-1, MAX_CELLS + 1):
            with self.assertRaises(ValueError):
                synthetic_payload(cells)

    def test_empty_and_malformed(self):
        self.assertEqual(python_backend(b""), b"")
        with self.assertRaises(struct.error):
            python_backend(b"bad")

    def test_comparator_rejects_mismatch(self):
        with self.assertRaises(AssertionError):
            assert_parity(struct.pack("<d", 0.0), struct.pack("<d", 1e-13))
        with self.assertRaises(AssertionError):
            assert_parity(struct.pack("<d", math.nan), struct.pack("<d", 0.0))
        with self.assertRaises(AssertionError):
            assert_parity(b"", struct.pack("<d", 0.0))

    def test_numpy_parity(self):
        backend = optional_numpy_backend()
        if backend is None:
            self.skipTest("NumPy not installed")
        payload = synthetic_payload(10_000)
        assert_parity(python_backend(payload), backend(payload))
        assert_parity(b"", backend(b""))


if __name__ == "__main__":
    unittest.main()
