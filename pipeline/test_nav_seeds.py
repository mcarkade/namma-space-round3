"""Floor height under each frame, on a synthetic two-storey scene; pits on stairs.

Run: python -m unittest pipeline.test_nav_seeds -v
"""
import re
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import nav  # noqa: E402

CELL = 0.05
ORIGIN = np.array([-1.0, -1.0])
RISE, TREAD = 0.175, 0.25


def patch(x0, x1, z0, z1, y, alpha):
    xs, zs = np.meshgrid(np.arange(x0, x1, CELL) + CELL / 2, np.arange(z0, z1, CELL) + CELL / 2)
    xyz = np.stack([xs.ravel(), np.full(xs.size, y), zs.ravel()], 1)
    return xyz, np.full(xs.size, alpha)


def scene():
    parts = [
        patch(0, 4, 0, 4, 0.0, 0.5),     # ground floor
        patch(0, 4, 0, 4, -0.7, 0.8),    # its reflection, denser than the floor itself
        patch(4, 8, 4, 6, 16 * RISE, 0.5),  # upper floor
    ]
    parts += [patch(4, 5, i * TREAD, (i + 1) * TREAD, (i + 1) * RISE, 0.5) for i in range(16)]  # stairs along +z
    xyz = np.concatenate([p[0] for p in parts]).astype(np.float32)
    alpha = np.concatenate([p[1] for p in parts])
    return nav.CellIndex(xyz, alpha, ORIGIN, CELL, 220, 220)


class SeedHeightTest(unittest.TestCase):
    def test_storeys_stairs_and_low_frames(self):
        rng = np.random.default_rng(0)
        ground = [(2.0, 0.0, 0.5 + 0.25 * i) for i in range(12)]
        low = [(1.0, -0.7, 0.5 + 0.25 * i) for i in range(8)]          # phone held 0.7 m lower
        stairs = [(4.5, (i + 1) * RISE, (i + 0.5) * TREAD) for i in range(16)]
        upper = [(6.0, 16 * RISE, 4.5 + 0.25 * i) for i in range(6)]
        walk = ground + low + stairs + upper
        feet = np.array([[x, y + rng.normal(0, 0.08), z] for x, y, z in walk])
        h = nav.seed_heights(scene(), feet, np.array([0.0, 16 * RISE]), ORIGIN, CELL)

        n0, n1, n2 = len(ground), len(ground) + len(low), len(ground) + len(low) + len(stairs)
        np.testing.assert_allclose(h[:n1], 0.0, atol=0.02)                  # floor, not the reflection
        np.testing.assert_allclose(h[n2:], 16 * RISE, atol=0.02)
        treads = np.array([y for _, y, _ in stairs])
        self.assertLess(np.abs(h[n1 + 2:n2 - 2] - treads[2:-2]).max(), RISE + 0.01)  # within one step
        self.assertTrue(np.all(np.diff(h[n1:n2]) >= -0.01))                  # never steps down going up

    def test_bare_floor_takes_the_level_not_a_floater(self):
        # A frame over a bare patch of floor (no floor Gaussians) with a floater 0.6 m up.
        flo = patch(10, 10.5, 2, 2.5, 0.6, 0.6)
        idx = nav.CellIndex(np.concatenate([scene_xyz(), flo[0]]).astype(np.float32),
                            np.concatenate([scene_alpha(), flo[1]]), ORIGIN, CELL, 260, 220)
        h = nav.seed_heights(idx, np.array([[10.25, 0.03, 2.25]]), np.array([0.0, 16 * RISE]), ORIGIN, CELL)
        self.assertAlmostEqual(float(h[0]), 0.0, places=3)


class PitTest(unittest.TestCase):
    def test_stair_foot_patch(self):
        """The 1.1 x 1 m patch at a stair foot from viewer/test/nav.test.js: one cell of
        the first step reads floor height (where the walker stuck). Only that cell is raised; a
        floor cell next to stray raised bits stays."""
        src = (Path(__file__).parent.parent / "viewer" / "test" / "nav.test.js").read_text(encoding="utf-8")
        rows = re.findall(r"'([^']*)'", re.search(r"const STAIR_FOOT = \[(.*?)\];", src, re.S).group(1))
        g = np.array([[np.nan if v == "N" else int(v) / 1000 for v in r.split(",")] for r in rows], np.float32)
        layers = g.reshape(2, 20, 22).copy()
        before = layers.copy()
        self.assertEqual(nav.fill_pits(layers, [0.0, 2.781]), 1)
        changed = np.argwhere(~np.isclose(before, layers, equal_nan=True))
        self.assertEqual(changed.tolist(), [[0, 10, 11]])
        self.assertAlmostEqual(float(layers[0, 10, 11]), 0.156, places=3)


class SpeckTest(unittest.TestCase):
    def test_small_specks_in_open_floor_open_and_nothing_else(self):
        h = np.zeros((1, 30, 30), np.float32)
        h[0, :, :2] = np.nan               # a wall along one side
        h[0, 10, 10] = h[0, 10, 11] = np.nan   # 2-cell speck in open floor: opens
        h[0, 20:22, 20:23] = np.nan        # 6-cell block (say a bin): stays
        h[0, 5, 2] = np.nan                # speck touching the wall: stays
        h[0, 25, 10] = np.nan              # speck next to a step: stays
        h[0, 24:27, 11] = 0.15
        layers = h.copy()
        self.assertEqual(nav.fill_specks(layers), 2)
        self.assertEqual(float(layers[0, 10, 10]), 0.0)
        self.assertTrue(np.isnan(layers[0, 20:22, 20:23]).all())
        self.assertTrue(np.isnan(layers[0, 5, 2]) and np.isnan(layers[0, 25, 10]))


def scene_parts():
    parts = [patch(0, 4, 0, 4, 0.0, 0.5), patch(0, 4, 0, 4, -0.7, 0.8), patch(4, 8, 4, 6, 16 * RISE, 0.5)]
    parts += [patch(4, 5, i * TREAD, (i + 1) * TREAD, (i + 1) * RISE, 0.5) for i in range(16)]
    return parts


def scene_xyz():
    return np.concatenate([p[0] for p in scene_parts()])


def scene_alpha():
    return np.concatenate([p[1] for p in scene_parts()])


if __name__ == "__main__":
    unittest.main()
