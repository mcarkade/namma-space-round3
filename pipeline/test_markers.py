"""Recorded stands and printed sheets, with known camera poses and tape distances."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from common import read_json, write_json
from markers import locate_markers, sheet_points


class MarkerTests(unittest.TestCase):
    def test_blank_handover_log_needs_no_measurements(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "capture_log.csv").write_text("take,start_marker,end_marker,verdict\n")
            write_json(root / "measurements.json", {"hold_offset_cm": None,
                       "lengths": [{"markers": ["M1", "M2"], "cm": None}]})
            report = locate_markers(root, root, root / "frames.json", root / "measurements.json")
            self.assertEqual(report, {"markers": {}, "measurements": [], "problems": []})

    def test_stairs_retake_and_conflicting_stands(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json(root / "manifest.json", {"eyeHeight": 1.4, "floors": [
                {"code": "FF", "y": 0.}, {"code": "SF", "y": 3.}]})
            survey = root / "measurements.json"
            write_json(survey, {"hold_offset_cm": 30, "lengths": [{"markers": ["M2", "M3"], "cm": 1000}]})
            log = root / "capture_log.csv"
            log.write_text("take,start_marker,end_marker,verdict\nR01,M1,M2,keep\nR02,M1,M3,reject\n"
                           "R03_SF_Wing.mp4,M2,M3,keep\n")
            videos = [["R01_Stairs_FF-SF.mp4", 0], ["R03_SF_Wing.mp4", 0]]
            frames, poses = [], {}
            for clip, ends in enumerate([[(1, 0, 0), (2, 3, 1)], [(2, 3, 1), (2, 3, 11)]], 1):
                for t in (0., .5, 1., 9., 9.5, 10.):
                    name = f"{clip}-{t}.jpg"
                    frames.append({"clip": clip, "time": t, "name": name})
                    centre = np.array(ends[t > 5]) + [0, 1.4, .3]
                    poses[name] = centre, np.array([0., 0., 1.])
            meta = root / "frames.json"
            write_json(meta, {"videos": videos, "frames": frames})
            with patch("markers.camera_poses", return_value=poses):
                report = locate_markers(root, root, meta, survey)
                self.assertFalse(report["problems"], report)
                self.assertEqual(report["measurements"][0]["error_m"], 0.)
                found = read_json(root / "markers.json")
                self.assertEqual(found["M2"]["floor"], 1)
                np.testing.assert_allclose(found["M3"]["position"], [2, 3, 11])
                combined = [dict(f, take=Path(videos[f["clip"] - 1][0]).stem,
                                 time=f["time"] + (11 if f["clip"] == 2 else 0), clip=1) for f in frames]
                write_json(meta, {"videos": [["R00_FF_Walk.mp4", 0]], "frames": combined})
                self.assertEqual(locate_markers(root, root, meta, survey)["markers"], found)
                write_json(meta, {"videos": videos, "frames": frames})
                for t in (0., .5, 1.):
                    poses[f"2-{t}.jpg"][0][0] += 2
                report = locate_markers(root, root, meta, survey)
                self.assertTrue(report["problems"])
                self.assertNotIn("M2", read_json(root / "markers.json"))

    def test_project_printed_sheet_onto_floor(self):
        import cv2
        import pycolmap
        dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
        image = np.full((600, 800), 255, dtype=np.uint8)
        image[245:355, 445:555] = cv2.aruco.generateImageMarker(dictionary, 7, 110)
        camera = pycolmap.Camera(model="PINHOLE", width=800, height=600, params=[900, 900, 400, 300])
        rotation = np.array([[1., 0., 0.], [0., 0., 1.], [0., -1., 0.]])
        [(key, pos)] = sheet_points(image, camera, np.array([1., 4.4, 2.]), rotation, 3.)
        self.assertEqual(key, "M7")
        np.testing.assert_allclose(pos, [1.1556, 3., 2.], atol=.005)


if __name__ == "__main__":
    unittest.main()
