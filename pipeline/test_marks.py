"""Check capture-mark timing, map placement, naming and plan anchors."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from common import read_json, write_json
from detect_places import Floor
from marks import Settings, camera_at, mark_times, name_from_plan, sign_name, snap_mark, write_places
from places import fit_plan, place_scene, publish_roster, read_scene, scene_names
from plan_read import Label


class MarkTests(unittest.TestCase):
    def test_refitting_one_floor_preserves_same_name_on_another(self):
        with TemporaryDirectory() as tmp:
            scene = Path(tmp)
            write_json(scene / "manifest.json", {"floors": [{"code": "GF", "y": 0}, {"code": "FF", "y": 3}],
                       "nav": {"layers": 1, "width": 40, "depth": 40, "origin": [0, 0], "cell": 0.1}})
            np.full((1, 40, 40), 3000, dtype="<i2").tofile(scene / "nav.bin")
            write_json(scene / "markers.json", {"M1": {"floor": 1, "position": [1, 3, 1]},
                                                "M2": {"floor": 1, "position": [2, 3, 1]}})
            write_json(scene / "pois.json", [{"id": "stairs", "floor": 0}, {"id": "stairs-ff", "floor": 1}])
            plan = scene / "plan.json"
            write_json(plan, {"version": 1, "floors": [{"floor": "FF", "metres_per_unit": 1,
                       "markers": [{"id": "M1", "at": [0, 0]}, {"id": "M2", "at": [1, 0]}],
                       "places": [{"name": "Stairs", "at": [1, 0], "category": "facility"}]}]})
            self.assertFalse(place_scene(scene, plan)["problems"])
            ground, first = read_json(scene / "pois.json")
            self.assertEqual(ground["floor"], 0)
            self.assertEqual(first["name"], "Stairs")

    def test_roster_uses_scene_indices_and_keeps_names_on_their_floor(self):
        with TemporaryDirectory() as tmp:
            scene = Path(tmp)
            floors = [{"name": "Library wing"}, {"code": "SF", "name": "Studios"}]
            write_json(scene / "manifest.json", {"floors": floors})
            survey = scene / "measurements.json"
            write_json(survey, {"floor_names": {"FF": "Library wing"},
                                "place_names": {"SF": ["Studio 101", "Lift"], "1F": ["Lab 101", "Lift"]}})
            self.assertEqual(publish_roster(scene, survey), [])
            self.assertEqual(read_json(scene / "place_names.json"),
                             [{"floor": i, "name": n} for i, n in
                              [(0, "Lab 101"), (0, "Lift"), (1, "Studio 101"), (1, "Lift")]])
            names = scene_names(survey, floors)
            number = Label("101", (0, 0, 60, 20), 0.99)
            self.assertEqual([sign_name([number], row) for row in names], ["Lab 101", "Studio 101"])
            write_json(survey, {})
            self.assertEqual(publish_roster(scene, survey), [])
            self.assertFalse((scene / "place_names.json").exists())

    def test_bad_sign_cannot_move_a_taped_plan_or_replace_its_pin(self):
        with TemporaryDirectory() as tmp:
            scene = Path(tmp)
            model = ([{"y": 0, "code": "FF"}], np.zeros((1, 100, 100)), np.array([0, 0]), .1)
            floor = {"floor": "FF", "metres_per_unit": 1,
                     "markers": [{"id": "M1", "at": [0, 0]}, {"id": "M2", "at": [1, 0]}],
                     "places": [{"name": "Office", "at": [3, 0], "category": "room"}]}
            markers = {"M1": {"floor": 0, "position": [1, 0, 1]}, "M2": {"floor": 0, "position": [2, 0, 1]}}
            marks = [{"id": "ocr", "name": "Office", "floor": 0, "position": [1, 0, 7], "name_source": "ocr"}]
            pois, fit = fit_plan({"version": 1, "floors": [floor]}, model, markers, mark_anchors=marks)
            np.testing.assert_allclose(pois[0]["position"], [4, 0, 1], atol=.051)
            write_json(scene / "pois.json", pois)
            suggestions = []
            name_from_plan(marks, pois, fit, Settings())
            write_places(scene, suggestions, marks, fit)
            self.assertEqual(read_json(scene / "pois.json"), pois)
            self.assertEqual([s["id"] for s in suggestions], ["ocr"])

    def test_clock_starts_at_first_pose_even_without_tracking(self):
        with TemporaryDirectory() as tmp:
            video = Path(tmp) / "take.mp4"
            video.with_name("take_poses.csv").write_text(
                "timestamp_ns,tracking_state\n750000000000000001,PAUSED\n750000000500000001,TRACKING\n")
            path = video.with_name("take_marks.csv")
            path.write_text("timestamp_ns,mark_number\n750000000125000001,1\nbroken,2\n750000000500000001,3\n")
            problems = []
            self.assertEqual(list(mark_times(video, path, problems)), [(1, 0.125), (3, 0.5)])
            self.assertIn("row 3", problems[0])
            video.with_name("take_poses.csv").unlink()
            problems.clear()
            self.assertEqual(list(mark_times(video, path, problems)), [])
            self.assertTrue(any("mark 3: no first pose" in problem for problem in problems))

    def test_interpolates_and_limits_nearest_to_short_window(self):
        times = [0., 0.5, 3.]
        centres = np.array([[0, 1, 0], [2, 1, 4], [30, 1, 40]])
        settings = dict(interpolation_gap=0.75, nearest_window=0.35)
        centre, how = camera_at(0.25, times, centres, **settings)
        np.testing.assert_allclose(centre, [1, 1, 2])
        self.assertEqual(how, "interpolated")
        self.assertEqual(camera_at(0.5, times, centres, **settings)[1], "registered")
        centre, how = camera_at(0.75, times, centres, **settings)
        np.testing.assert_allclose(centre, centres[1])
        self.assertEqual(how, "nearest")
        self.assertEqual(camera_at(1.5, times, centres, **settings), (None, None))
        self.assertEqual(camera_at(0.25, [], [], **settings), (None, None))

    def test_drop_prefers_correct_floor_and_uses_cell_height(self):
        nav = np.array([[[0, np.nan]], [[np.nan, 3060]]])
        origin = np.array([0., 0.])
        floors = [Floor(height, nav, origin, 1.) for height in (0., 3.)]
        centre = np.array([0.65, 4.4, 0.5])
        floor, pos = snap_mark(centre, 1.4, floors, nav, floor_tolerance=0.7, snap_max=1.)
        self.assertEqual(floor, 1)
        np.testing.assert_allclose(pos, [1.5, 3.06, 0.5])
        with self.assertRaisesRegex(ValueError, "no walkable cell"):
            snap_mark(centre, 1.4, floors, nav, floor_tolerance=0.7, snap_max=0.5)
        with self.assertRaisesRegex(ValueError, "between walkable floor"):
            snap_mark(np.array([0.5, 2.9, 0.5]), 1.4, floors, nav, floor_tolerance=0.7, snap_max=1.)

    def test_matching_abstains_on_ambiguous_signs(self):
        sign = Label("VK I65", (0, 0, 60, 20), 0.99)
        self.assertEqual(sign_name([sign], ["VK 165", "VK 166"]), "VK 165")
        number = Label("165", (0, 0, 60, 20), 0.99)
        self.assertIsNone(sign_name([number], ["VK 165", "Lab 165"]))
        other = Label("VK 166", (0, 80, 60, 100), 0.99)
        self.assertIsNone(sign_name([sign, other], ["VK 165", "VK 166"]))

    def test_ocr_then_unique_plan_then_editor(self):
        marks = [
            {"id": "mark-1", "floor": 0, "position": [1, 0, 1], "name": "Library", "name_source": "ocr"},
            {"id": "mark-2", "floor": 0, "position": [2.1, 0, 1]},
            {"id": "mark-3", "floor": 0, "position": [3.5, 0, 1], "thumbnail": "data:image/jpeg;base64,AAAA"},
            {"id": "mark-4", "floor": 1, "position": [2.1, 3, 1]},
        ]
        plan = [{"id": k, "floor": 0, "position": [x, 0, 1], "name": name,
                 "category": "room", "aliases": []}
                for k, x, name in (("a", 1, "Admin"), ("b", 2, "Lab"), ("c", 3.3, "Hall"),
                                   ("d", 3.7, "Office"))]
        fitted = {"transform": {"scale": 1}, "ambiguous": False,
                  "places": [{"id": poi["id"], "flagged": False} for poi in plan]}
        fit = {"floors": [fitted]}
        name_from_plan(marks, plan, fit, Settings())
        self.assertEqual([(m.get("name"), m.get("name_source")) for m in marks],
                         [("Library", "ocr"), ("Lab", "plan"), (None, None), (None, None)])
        fitted["ambiguous"] = True
        probe = {"floor": 0, "position": [2.1, 0, 1]}
        name_from_plan([probe], plan, fit, Settings())
        self.assertNotIn("name", probe)
        with TemporaryDirectory() as tmp:
            scene = Path(tmp)
            write_json(scene / "pois.json", plan)
            suggestions = []
            write_places(scene, suggestions, marks, fit)
            self.assertEqual([p["id"] for p in suggestions], ["mark-3", "mark-4"])
            self.assertEqual(suggestions[0]["thumbnail"], marks[2]["thumbnail"])
            self.assertEqual(suggestions[0]["source"], "capture_mark")
            placed = {p["id"]: p for p in read_json(scene / "pois.json")}
            self.assertEqual(placed["b"]["position"], [2.1, 0, 1])
            self.assertEqual(placed["b"]["capture_name_source"], "plan")
            self.assertEqual(placed["mark-1"]["name"], "Library")
            self.assertEqual(placed["mark-1"]["capture_name_source"], "ocr")

    def test_named_marks_anchor_unmarked_plan_doors(self):
        with TemporaryDirectory() as tmp:
            scene = Path(tmp)
            write_json(scene / "manifest.json", {"floors": [{"name": "First floor", "code": "FF", "y": 0}],
                       "nav": {"layers": 1, "width": 40, "depth": 40, "origin": [0, 0], "cell": 0.1}})
            np.zeros((1, 40, 40), dtype="<i2").tofile(scene / "nav.bin")
            plan = {"version": 1, "floors": [{"floor": "FF", "metres_per_unit": 1, "places": [
                {"name": name, "category": "room", "at": [x, 0]}
                for name, x in (("Lab", 0), ("Library", 1), ("Office", 2))]}]}
            anchors = [{"id": f"mark-{i}", "name": name, "position": [1, 0, 1 + i], "floor": 0}
                       for i, name in enumerate(("Lab", "Library"))]
            pois, report = fit_plan(plan, read_scene(scene), {}, mark_anchors=anchors)
            self.assertEqual(report["problems"], [])
            self.assertEqual([m["id"] for m in report["floors"][0]["markers"]], ["mark-0", "mark-1"])
            np.testing.assert_allclose(pois[2]["position"], [1., 0., 3.], atol=0.051)


if __name__ == "__main__":
    unittest.main()
