"""Placement checks without downloading object or OCR weights."""
from argparse import Namespace
import unittest
from unittest.mock import patch

import numpy as np
import pycolmap

from detect_places import Floor, Sighting, View, organizer_names, place_sightings, plate, sign_reader
from plan_read import Label


class PlaceDetectionTest(unittest.TestCase):
    def setUp(self):
        self.args = Namespace(max_range=10, min_frames=3, reprojection=0.005,
                              min_baseline=0.12, min_angle=3, snap_max=0.5, merge_distance=0.6)
        self.camera = pycolmap.Camera(model="PINHOLE", width=1000, height=800, params=[800, 800, 500, 400])
        self.floor = Floor(0, np.zeros((1, 15, 40)), np.array([-2, 0]), 0.1)

    def sighting(self, frame, centre, target):
        view = View(frame, self.camera, np.asarray(centre, dtype=float), np.eye(3), 0)
        delta = target - view.centre
        ray = delta / np.linalg.norm(delta)
        return Sighting(view, ray, delta[:2] / delta[2], 0.9, ("Door", "room", None), "object")

    def test_two_doors_and_one_outlier(self):
        points = np.array([[-0.9, 1.1, 1.2], [1.0, 1.1, 1.2]])
        group = [self.sighting(f"{i}.jpg", (x, 1.4, 0), p)
                 for i, x in enumerate((-0.4, 0, 0.4)) for p in points]
        group.append(self.sighting("wrong.jpg", (0, 1.4, 0), np.array([3, 0.5, 1])))
        actual = place_sightings(group, [self.floor], self.args)
        self.assertEqual(len(actual), 2)
        self.assertEqual({p["frames_seen"] for p in actual}, {3})
        for suggestion, point in zip(sorted(actual, key=lambda p: p["position"][0]), points):
            np.testing.assert_allclose(suggestion["position"], [point[0], 0, point[2]], atol=0.051)

    def test_boxes_in_one_frame_and_rotating_in_place_do_not_triangulate(self):
        p = np.array([0.5, 1.2, 1.0])
        group = [self.sighting("one.jpg", (x, 1.4, 0), p) for x in (0, 0.2, 0.4)]
        self.assertEqual(place_sightings(group, [self.floor], self.args), [])
        group = [self.sighting(f"{i}.jpg", (0, 1.4, 0), p) for i in range(3)]
        self.assertEqual(place_sightings(group, [self.floor], self.args), [])

    def test_single_view_can_use_nav_edge_when_requested(self):
        p = np.array([0.2, 1.4, 2.0])
        group = [self.sighting("one.jpg", (0, 1.4, 0), p)]
        self.assertEqual(place_sightings(group, [self.floor], self.args), [])
        self.args.min_frames = 1
        [suggestion] = place_sightings(group, [self.floor], self.args)
        self.assertEqual(suggestion["frames_seen"], 1)
        np.testing.assert_allclose(suggestion["position"], [0.15, 0, 1.45], atol=0.051)

    def test_organizer_label_and_unrelated_text(self):
        self.assertEqual(plate("179", {"179": "East 179"}), ("East 179", "room", "East 179"))
        self.assertIsNone(plate("Please keep this doorway clear", {}))

    def test_sign_uses_number_aliases_from_its_floor_only(self):
        aliases = [organizer_names(row)[1] for row in (["Lab 101"], ["Studio 101"], ["East 101", "West 101"])]
        with patch("plan_read.rapid_ocr") as engine:
            engine.return_value.return_value = [Label("101", (0, 0, 20, 10), .99)]
            read = sign_reader(aliases, .8)
            matches = [next(read(np.zeros((10, 20, 3)), i))[2][2] for i in range(3)]
            self.assertEqual(matches, ["Lab 101", "Studio 101", None])


if __name__ == "__main__":
    unittest.main()
