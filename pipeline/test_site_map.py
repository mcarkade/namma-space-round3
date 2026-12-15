"""Two captures of the same physical floor, with independent origins and camera yaw."""
from pathlib import Path
import tempfile
import unittest

import numpy as np
from PIL import Image

from common import read_json, write_json
from places import Similarity
from site_map import site_map


class SiteMap(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.scenes = [root / "west", root / "east"]
        self.out = root / "combined.json"
        self.floor = {"floor": "FF", "metres_per_unit": .025, "markers": []}
        for i, scene in enumerate(self.scenes):
            scene.mkdir()
            floors = [{"name": "First floor", "code": "FF", "y": 3.1 * i}]
            if i:
                floors.insert(0, {"name": "Ground floor", "code": "GF", "y": 0})
            nav = {"layers": 1, "width": 160, "depth": 60, "cell": .1, "origin": [-2, -1]}
            write_json(scene / "manifest.json", {"name": scene.name.title(), "floors": floors, "nav": nav})
            np.full((60, 160), 3100 * i, dtype="<i2").tofile(scene / "nav.bin")
            markers = {}
            for j, (x, z) in enumerate([(0, 0), (12, 0), (4, 3)]):
                key = f"M{3*i+j+1}"
                markers[key] = {"floor": i, "position": [x, floors[i]["y"], z]}
                plan_xy = (31 - z, 2 + x) if i else (x + 5, z + 6)
                self.floor["markers"].append({"id": key, "at": [v * 40 for v in plan_xy]})
            write_json(scene / "markers.json", markers)

    def run_fit(self):
        site_map({"version": 1, "floors": [self.floor]}, "FF", self.scenes, self.out)
        return read_json(self.out)

    def test_separate_wings_keep_the_gap(self):
        result = self.run_fit()
        self.assertEqual(result["problems"], [])
        west, east = result["scenes"]
        self.assertEqual([west["floor"], east["floor"]], [0, 1])
        np.testing.assert_allclose(Similarity(**west["transform"]).apply([8, 1]), [13, 7])
        np.testing.assert_allclose(Similarity(**east["transform"]).apply([8, 1]), [30, 10])
        with Image.open(self.out.with_suffix(".png")) as preview:
            pixels = np.asarray(preview)[preview.height // 2]
            painted = np.where((pixels != 255).any(axis=1))[0]
            self.assertGreater(np.diff(painted).max(), preview.width / 6)

    def test_two_markers_are_only_a_preview(self):
        self.floor["markers"].pop()
        result = self.run_fit()
        self.assertFalse(result["scenes"][1]["checked"])
        self.assertIn("third marker", result["problems"][0])
        self.floor["markers"].pop()
        result = self.run_fit()
        self.assertEqual(len(result["scenes"]), 1)
        self.assertIn("two common markers", result["problems"][0])

    def test_bad_fit_excluded_but_other_wing_survives(self):
        for marker, axis, message in [(3, 1, "3%"), (5, 0, "M6")]:
            with self.subTest(marker=marker):
                self.floor["markers"][marker]["at"][axis] += 40
                result = self.run_fit()
                self.assertIn(message, result["problems"][0])
                self.assertEqual([r["id"] for r in result["scenes"]], ["west"])
                self.floor["markers"][marker]["at"][axis] -= 40

    def test_displaced_markers_cannot_locate_a_different_scene(self):
        path = self.scenes[0] / "markers.json"
        markers = read_json(path)
        for marker in markers.values():
            marker["position"][0] -= 100
        write_json(path, markers)
        result = self.run_fit()
        self.assertIn("outside the mapped floor", result["problems"][0])
        self.assertEqual([r["id"] for r in result["scenes"]], ["east"])


if __name__ == "__main__":
    unittest.main()
