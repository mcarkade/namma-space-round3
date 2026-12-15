"""Checks for people.py's mask undistortion: python test_people.py"""
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np
import pycolmap

from people import remap_tables, summary, write_mask


def cams(dist):
    a = pycolmap.Camera(model="OPENCV", width=640, height=360, params=[500, 500, 320, 180, *dist])
    b = pycolmap.Camera(model="PINHOLE", width=600, height=340, params=[480, 480, 300, 170])
    return a, b


def test_no_distortion_is_a_shift_and_scale():
    a, b = cams([0, 0, 0, 0])
    mx, my = remap_tables(a, b)
    # destination pixel (u, v) looks up source (320 + (u - 300) * 500/480, 180 + (v - 170) * 500/480)
    for u, v in [(0, 0), (300, 170), (599, 339)]:
        assert abs(mx[v, u] - (320 + (u - 300) * 500 / 480)) < 1e-3
        assert abs(my[v, u] - (180 + (v - 170) * 500 / 480)) < 1e-3


def test_distorted_point_lands_where_opencv_says():
    a, b = cams([-0.12, 0.03, 0.001, -0.002])
    mx, my = remap_tables(a, b)
    K = np.array([[500, 0, 320], [0, 500, 180], [0, 0, 1.0]])
    src = np.array([[[50.0, 40.0]]])
    und = cv2.undistortPoints(src, K, np.array([-0.12, 0.03, 0.001, -0.002]))[0, 0]
    u, v = 480 * und[0] + 300, 480 * und[1] + 170
    # sample the table at the undistorted position: it must point back at the source pixel
    x = cv2.remap(mx, np.float32([[u]]), np.float32([[v]]), cv2.INTER_LINEAR)[0, 0]
    y = cv2.remap(my, np.float32([[u]]), np.float32([[v]]), cv2.INTER_LINEAR)[0, 0]
    assert abs(x - 50) < 0.05 and abs(y - 40) < 0.05, (x, y)


def test_mask_grows_and_summary():
    person = np.zeros((100, 200), bool)
    person[40:60, 90:110] = True
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "mask.png"
        frac = write_mask(path, person)
        m = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    assert m[50, 100] == 0 and m[0, 0] == 255 and frac > person.mean()
    s = summary({"a.jpg": 0.0, "b.jpg": frac, "c.jpg": 0.7})
    assert s["frames_with_people"] == 2 and s["mostly_masked"] == ["c.jpg"]


if __name__ == "__main__":
    for name, f in list(globals().items()):
        if name.startswith("test_"):
            f()
            print("ok", name)
