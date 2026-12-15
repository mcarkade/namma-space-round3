"""PLY read/write round trip. Run: python pipeline/test_ply.py"""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from ply import read_vertices, write_vertices  # noqa: E402


class PlyTest(unittest.TestCase):
    def test_round_trip_binary(self):
        rng = np.random.default_rng(0)
        v = np.zeros(1000, dtype=[("x", "<f4"), ("y", "<f4"), ("opacity", "<f4"), ("label", "u1"), ("id", "<i4")])
        for n in ("x", "y", "opacity"):
            v[n] = rng.normal(size=len(v))
        v["label"], v["id"] = rng.integers(0, 255, len(v)), np.arange(len(v)) - 500
        with tempfile.TemporaryDirectory() as d:
            write_vertices(Path(d) / "a.ply", v)
            w = read_vertices(Path(d) / "a.ply")
        self.assertEqual(w.dtype.names, v.dtype.names)
        for n in v.dtype.names:
            np.testing.assert_array_equal(w[n], v[n])

    def test_big_endian_and_ascii(self):
        with tempfile.TemporaryDirectory() as d:
            big = Path(d) / "b.ply"
            big.write_bytes(b"ply\nformat binary_big_endian 1.0\ncomment x\nelement vertex 2\nproperty float x\n"
                            b"property double y\nend_header\n" + np.array([1.5, -2.0], ">f4").tobytes()[:4]
                            + np.array([3.25], ">f8").tobytes() + np.array([-2.0], ">f4").tobytes()
                            + np.array([7.0], ">f8").tobytes())
            v = read_vertices(big)
            np.testing.assert_array_equal(v["x"], [1.5, -2.0])
            np.testing.assert_array_equal(v["y"], [3.25, 7.0])
            text = Path(d) / "c.ply"
            text.write_text("ply\nformat ascii 1.0\nelement vertex 2\nproperty float x\nproperty uchar r\nend_header\n"
                            "0.5 10\n-1 200\n")
            v = read_vertices(text)
            np.testing.assert_array_equal(v["x"], [0.5, -1.0])
            np.testing.assert_array_equal(v["r"], [10, 200])


if __name__ == "__main__":
    unittest.main()
