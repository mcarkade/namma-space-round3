"""Exercise the plan fit, snapping, and soft failure. python pipeline/test_places.py"""
import math
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np
from scipy.spatial import cKDTree

from common import read_json, write_json
from places import Similarity, area_fit, fit_plan, make_poi, rasterize, umeyama, unique_id
from run import place_from_plan


def grid(shapes, stairs, transform, origin, cell):
    model, steps = np.zeros((180, 200), dtype=bool), np.zeros((180, 200), dtype=bool)
    footprint, (col, row) = rasterize(shapes, transform, cell, origin)
    h, w = footprint.shape
    model[row:row+h, col:col+w] = footprint
    for x, z in transform.apply(stairs):
        c, r = np.floor((np.array([x, z]) - origin) / cell).astype(int)
        steps[r-2:r+3, c-2:c+3] = True
    return model, steps


def main():
    truth = Similarity(1.14, math.radians(33), 0.83, -0.65)
    pts = np.array([[0, 0], [7, 0], [5, 3]])
    for count in (2, 3):
        markers = pts[:count]
        recovered = umeyama(markers, truth.apply(markers))
        assert np.allclose(recovered.apply(pts), truth.apply(pts))

    origin, cell = np.array([-9., -8.]), 0.1
    shapes = [(np.array([[-4, 0], [4, 0], [4, 3]]), 0.68),
              (np.array([[-3, -1], [-1, -1], [-1, -3], [-3, -3]]), 0)]
    stairs = np.array([[4, 3.4]])
    mask, stair_mask = grid(shapes, stairs, truth, origin, cell)
    best, _ = area_fit(shapes, stairs, mask, stair_mask, origin, cell, 1, pts)
    assert best.iou > 0.9 and np.allclose(best.transform.apply(pts), truth.apply(pts), atol=0.18), best

    symmetric = [(np.array([[-4, 0], [4, 0]]), 0.7)]
    stairs = np.array([[3, 1]])
    mask, stair_mask = grid(symmetric, stairs, Similarity(1, 0, 0, 0), origin, cell)
    best, alternate = area_fit(symmetric, [], mask, stair_mask, origin, cell, 1, pts)
    assert alternate and best.score - alternate.score < 0.03, (best, alternate)
    best, alternate = area_fit(symmetric, stairs, mask, stair_mask, origin, cell, 1, pts)
    assert np.allclose(best.transform.apply(pts), pts, atol=0.18), best
    assert alternate is None or best.score - alternate.score >= 0.03, (best, alternate)

    tree = cKDTree([[0., 0.], [2., 3.]])
    place = {"name": "VK 165", "category": "room"}
    poi, check = make_poi(place, 1, 3., [1.8, 3.], tree, 2.5)
    taken = set()
    assert [unique_id("stairs", c, taken) for c in ("FF", "SF", "SF")] == ["stairs", "stairs-sf", "stairs-sf-2"], taken
    assert poi == {"id": "vk-165", "name": "VK 165", "category": "room", "aliases": ["165"],
                   "floor": 1, "position": [2., 3., 3.]}, poi
    assert math.isclose(check["snapped_m"], 0.2) and not check["flagged"], check
    poi, check = make_poi(place, 1, 3., [9., 3.], tree, 2.5)
    assert poi["position"] == [9., 3., 3.] and check["snapped_m"] is None and check["flagged"], (poi, check)

    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        scene, out = root / "scene", root / "out"
        scene.mkdir()
        floor = {"name": "Library wing", "y": 0., "code": "FF"}
        nav = np.zeros((1, 32, 32), dtype="<i2")
        bad = {"floor": "SF", "metres_per_unit": 1}
        pois, report = fit_plan({"version": 1, "floors": [bad]}, ([floor], nav, np.array([0, 0]), 0.1), {})
        assert not pois and report["floors"][0]["method"] == "failed" and report["problems"], report
        write_json(scene / "manifest.json", {"floors": [floor], "nav": {"layers": 1, "depth": 32,
                   "width": 32, "origin": [0, 0], "cell": 0.1}})
        nav.tofile(scene / "nav.bin")
        hand = {"id": "desk", "name": "Desk", "category": "item", "aliases": [],
                "floor": 0, "position": [0, 0, 0]}
        write_json(scene / "pois.json", [hand, {**hand, "id": "vk-165"}])
        write_json(scene / "markers.json", {"A": {"floor": 0, "position": [1, 0, 1]},
                                            "B": {"floor": 0, "position": [2, 0, 1]}})
        image = root / "sketch.png"
        image.write_bytes(b"plan image")
        floor_plan = {"floor": "FF", "metres_per_unit": 1, "image": image.name,
                      "markers": [{"id": "A", "at": [0, 0]}, {"id": "B", "at": [1, 0]}],
                      "places": [{**place, "at": [1, 0]}]}
        plan = root / "plan.json"
        write_json(plan, {"version": 1, "floors": [bad, floor_plan]})
        command = [sys.executable, Path(__file__).with_name("places.py"), "--scene", scene, "--plan", plan, "--out", out]
        subprocess.run(command, check=True)
        assert read_json(scene / "pois.json")[1]["name"] == "Desk"
        merged = read_json(out / "pois.json")
        assert merged[0] == hand and merged[1]["name"] == "VK 165", merged
        report = read_json(out / "plan_fit.json")
        fitted = report["floors"][1]
        assert fitted["method"] == "markers" and (out / fitted["image"]).read_bytes() == image.read_bytes(), fitted
        assert all(m["residual_m"] < 1e-9 for m in fitted["markers"]), fitted

        floor_plan["markers"].append({"id": "entry", "at": [1, 0], "role": "door"})
        floor_plan["places"][0]["door_marker"] = "entry"
        local, local_report = fit_plan({"version": 1, "floors": [floor_plan]},
                                      ([floor], nav, np.array([0, 0]), 0.1),
                                      {**read_json(scene / "markers.json"),
                                       "entry": {"floor": 0, "position": [2, 0, 2]}})
        assert np.allclose(local[0]["position"], [2, 0, 2], atol=0.06), local
        assert math.isclose(local_report["floors"][0]["places"][0]["door_correction_m"], 1)

        survey = root / "measurements.json"
        write_json(survey, {"floor_names": {"FF": "Library wing"}})
        legacy = read_json(scene / "manifest.json")
        del legacy["floors"][0]["code"]
        write_json(scene / "manifest.json", legacy)
        problems = place_from_plan(scene, plan, survey)["problems"]
        assert len(problems) == 1 and "SF" in problems[0], problems
        assert read_json(scene / "pois.json")[1]["name"] == "VK 165"
        assert place_from_plan(scene, root / "missing.json", survey)["problems"]
        assert read_json(scene / "pois.json")[1]["name"] == "VK 165"
    print("places: all checks passed")


if __name__ == "__main__":
    main()
