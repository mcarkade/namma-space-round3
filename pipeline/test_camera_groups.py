"""Run with python pipeline/test_camera_groups.py. No COLMAP executable needed."""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import camera_groups
import sfm
from common import write_json


class CameraGroups(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.w = Path(temp.name)
        self.db = self.w / "database.db"
        # The first video was split into two takes, so c03 belongs to clip 2.
        self.frames = [{"name": f"c{take:02d}_{i:05d}.jpg", "clip": clip}
                       for take, clip in enumerate([1, 1, 2, 3], 1) for i in range(3)]
        self.names = [frame["name"] for frame in self.frames]
        self.args = SimpleNamespace(masks=self.w / "masks", max_features=4096)

    def groups(self, spec):
        return camera_groups.partition(camera_groups.parse(spec, 3), self.frames, self.names)

    def cache(self, spec):
        link = sqlite3.connect(self.db)
        link.execute("CREATE TABLE images (name TEXT PRIMARY KEY, camera_id INTEGER)")
        for camera_id, members in self.groups(spec).items():
            link.executemany("INSERT INTO images VALUES (?, ?)", [(n, camera_id) for n in members])
        link.commit()
        link.close()

    def test_bad_input(self):
        for spec in ("", "1,2", "1,1,2,2", "-1,1,2", "1,0,2", "1,,2", "one,1,2", "1.0,1,2"):
            with self.subTest(spec=spec), self.assertRaisesRegex(ValueError, "--camera-groups"):
                self.groups(spec)
        for bad in ({"clip": 0}, {"clip": 4}, {"clip": False}, {"name": self.names[1]}, {"name": "other.jpg"}):
            with self.subTest(bad=bad), patch.dict(self.frames[0], bad), self.assertRaisesRegex(ValueError, "frames.json"):
                self.groups("1,1,2")

    def test_grouped_extraction_keeps_takes_masks_and_one_database(self):
        groups = self.groups("8, 2, 8")
        self.assertEqual(groups, {8: self.names[:6] + self.names[9:], 2: self.names[6:9]})
        with patch.object(sfm, "run") as run:
            sfm.extract_features("colmap", self.db, self.args, self.w, groups, self.w, None)
        self.assertEqual(run.call_count, 2)
        for call, expected in zip(run.call_args_list, groups.values()):
            cmd = call.args[0]
            self.assertEqual(cmd[cmd.index("--database_path") + 1], self.db)
            self.assertEqual(cmd[cmd.index("--ImageReader.mask_path") + 1], self.args.masks)
            self.assertEqual(cmd[cmd.index("--ImageReader.single_camera") + 1], 1)
            self.assertEqual(cmd[cmd.index("--image_list_path") + 1].read_text().splitlines(), expected)

    def test_default_is_one_extraction(self):
        self.args.masks = None
        for spec in (None, "2,2,2"):
            with patch.object(sfm, "run") as run:
                sfm.extract_features("colmap", self.db, self.args, self.w, self.groups(spec), self.w, None)
            run.assert_called_once()
            cmd = run.call_args.args[0]
            self.assertNotIn("--image_list_path", cmd)
            self.assertNotIn("--ImageReader.mask_path", cmd)

    def test_cached_camera_ids_are_independent_of_group_numbers(self):
        self.cache("5,9,5")
        sfm.check_database(self.db, self.names, self.groups("1,2,1"))
        for spec in (None, "1,1,2", "1,2,3"):
            with self.assertRaisesRegex(SystemExit, "camera groups"):
                sfm.check_database(self.db, self.names, self.groups(spec))
        with self.assertRaisesRegex(SystemExit, "other frames"):
            sfm.check_database(self.db, self.names[:-1], self.groups(None))

    def test_wrong_groups_leave_saved_scene_untouched(self):
        images = self.w / "images"
        images.mkdir()
        for name in self.names:
            (images / name).touch()
        meta = self.w / "frames.json"
        write_json(meta, {"videos": [["a", 1], ["b", 1], ["c", 1]], "frames": self.frames})
        scene = self.w / "scene"
        scene.mkdir()
        self.cache(None)
        argv = ["sfm.py", "--images", str(images), "--frames-json", str(meta), "--work", str(self.w),
                "--camera-groups", "1,1,2", "--reuse-matches"]
        with patch.object(sys, "argv", argv), self.assertRaisesRegex(SystemExit, "camera groups"):
            sfm.main()
        self.assertTrue(scene.exists())
        sfm.check_database(self.db, self.names, self.groups(None))


if __name__ == "__main__":
    unittest.main()
