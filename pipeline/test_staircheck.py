"""python pipeline/test_staircheck.py"""
import json
import sys
import tempfile
from pathlib import Path

import numpy as np

import run as R
import staircheck as S
from folders import staircase

LOWER, UPPER = 1.4, 4.4   # camera heights on two floors 3 m apart


def turning(side=0.0, n=300):
    """Up a staircase that turns back at a half-landing. side: metres to the walker's left of its middle."""
    t = np.linspace(0, 1, n)
    x = np.interp(t, [0, .15, .4, .6, .85, 1], [-2, 0, 3, 3, 0, -2])
    y = np.interp(t, [0, .15, .4, .6, .85, 1], [0, 0, 1.5, 1.5, 3, 3]) + LOWER
    z = np.interp(t, [0, .4, .6, 1], [0, 0, 1.6, 1.6]) + side * np.interp(t, [0, .4, .6, 1], [1, 1, -1, -1])
    return np.stack([x, y, z], 1)


def straight(side=0.0, n=300):
    t = np.linspace(0, 1, n)
    return np.stack([np.interp(t, [0, .15, .85, 1], [-2, 0, 6, 8]), np.interp(t, [0, .15, .85, 1], [0, 0, 3, 3]) + LOWER,
                     np.full(n, side)], 1)


def surfaces(path, seed=0):
    """Points on uneven steps and side walls around the middle of a staircase."""
    rng = np.random.default_rng(seed)
    c = path[rng.integers(0, len(path), 12000)]
    wall = rng.random(len(c)) < 0.6
    z = np.where(wall, np.where(rng.random(len(c)) < 0.5, -1.3, 1.3), rng.uniform(-1.3, 1.3, len(c)))
    up = np.where(wall, rng.uniform(-1.2, 0.6, len(c)), -1.4)
    p = c + np.stack([np.zeros(len(c)), up, z], 1)
    p[:, 1] += 0.1 * np.sin(7 * p[:, 0])
    return p


def compare(up, down, up_points=np.empty((0, 3)), down_points=np.empty((0, 3)), shared=0):
    return S.compare(up, down[::-1], LOWER, UPPER, up_points, down_points, shared)


def test_takes_on_the_same_stairs_pass_even_without_shared_points():
    got = compare(turning(), turning())
    assert got["result"] == "joined" and got["apart_m"] == 0 and got["shared_points"] == 0, got


def test_walkers_on_opposite_sides_of_a_turning_staircase_pass():
    got = compare(turning(0.4), turning(-0.4))
    assert got["result"] == "joined" and got["apart_m"] < 0.3, got
    assert min(got["parts_m"]["lower flight"], got["parts_m"]["upper flight"]) > 0.7, got


def test_a_take_placed_a_metre_away_is_found_in_any_direction_and_whatever_it_shares():
    for move in ((0, 0, 1.0), (1.0, 0, 0), (-0.7, 0, 0.7)):
        for path in (turning(), straight()):
            for shared in (0, 85):
                got = compare(path, path + move, surfaces(path, 1), surfaces(path, 2) + move, shared)
                assert got["result"] == "apart" and 0.9 < got["apart_m"] < 1.1, (move, got)


def test_wide_straight_stairs_walked_on_both_sides_pass_when_the_surfaces_meet():
    mid = straight()
    got = compare(straight(0.5), straight(-0.5), surfaces(mid, 1), surfaces(mid, 2))
    assert got["result"] == "joined" and got["apart_m"] > S.MAX_APART, got
    got = compare(straight(0.5), straight(-0.5))   # nothing seen by either take: no evidence that they meet
    assert got["result"] == "apart", got


def test_pausing_at_one_end_of_the_landing_does_not_move_it():
    up = turning()
    k = int(np.argmin(np.abs(np.linspace(0, 1, len(up)) - .42)))
    got = compare(np.insert(up, k, np.repeat(up[k:k + 1], 200, 0), 0), turning())
    assert got["result"] == "joined" and got["apart_m"] < 0.2, got


def test_too_few_frames_on_the_stairs_is_not_a_rejection():
    up = turning()
    got = compare(up[(up[:, 1] < 2.8) | (up[:, 1] > 4.2)], up)
    assert got["result"] == "not compared", got


def test_letters_and_directions():
    assert staircase("stairs2-3") == ("A", 2, 3, True) and staircase("stairs3-2") == ("A", 2, 3, False)
    assert staircase("stairsB3-2") == ("B", 2, 3, False) and staircase("stairs0--1") == ("A", -1, 0, False)
    assert staircase("stairs-1-0") == ("A", -1, 0, True) and staircase("floor2") is None


class Pose:
    has_pose = True

    def __init__(self, name, centre):
        self.name, self.image_id, self.centre = name, name, centre

    def projection_center(self):
        return self.centre


def model(takes):
    """Run check() on a faked model. takes: {folder: path}, or a list of (folder, path) for repeated folders."""
    d = Path(tempfile.mkdtemp())
    takes = list(takes.items()) if isinstance(takes, dict) else takes
    frames, images = [], {}
    for clip, (folder, path) in enumerate(takes, 1):
        for i, p in enumerate(path):
            name = f"c{clip:02d}_{i:05d}.jpg"
            frames.append({"name": name, "folder": folder, "clip": clip, "time": i / 6})
            images[name] = Pose(name, p)
    (d / "frames.json").write_text(json.dumps({"frames": frames, "videos": [[f"R{i}.MOV", 1] for i in range(1, len(takes) + 1)]}))

    class Fake:
        def Reconstruction(self, _):
            return type("Rec", (), {"images": images, "points3D": {}})()
    real, sys.modules["pycolmap"] = sys.modules.get("pycolmap"), Fake()
    try:
        return S.check(d, d / "frames.json")
    finally:
        if real is None:
            del sys.modules["pycolmap"]
        else:
            sys.modules["pycolmap"] = real


def test_staircases_are_compared_only_with_themselves():
    floor = lambda y: np.tile([0.0, y, 0.0], (20, 1)) + np.random.default_rng(0).normal(0, .01, (20, 3))
    floors = {"floor2": floor(LOWER), "floor3": floor(UPPER)}
    up, down, far = turning(), turning()[::-1], np.array([30.0, 0, 0])
    assert model({**floors, "stairs2-3": up, "stairsB3-2": down + far}) == []
    got = model({**floors, "stairs2-3": up, "stairs3-2": down, "stairsB2-3": up + far, "stairsB3-2": down + far + [0, 0, 1]})
    assert [(j["staircase"], j["result"]) for j in got] == [("A", "joined"), ("B", "apart")], got
    assert got[1]["videos"] == ["R5.MOV", "R6.MOV"], got
    assert model({**floors, "stairs2-3": up}) == []
    assert model({"floor2": floor(LOWER), "stairs2-3": up, "stairs3-2": down}) == []   # the upper floor is missing
    repeat = model([*floors.items(), ("stairs2-3", up), ("stairs3-2", down), ("stairs3-2", down + [0, 0, 1])])
    assert [j["result"] for j in repeat] == ["joined", "apart"], repeat


def test_run_retries_a_doubled_staircase_and_reports_a_warning():
    w = Path(tempfile.mkdtemp())
    real = R.run

    def fake(code, warnings=()):
        def go(cmd, log=None):
            out = Path(cmd[-1])
            out.write_text(json.dumps({"warnings": list(warnings)}))
            if out.name == "stair_check.json" and code:
                raise SystemExit(code)
        return go
    try:
        R.NOTES.clear()
        R.run = fake(S.DOUBLED)
        for anyway in (False, True):   # a final build maps again too
            try:
                R.check_paths(w, w, w / "frames.json", anyway)
                raise AssertionError("a doubled staircase was accepted")
            except SystemExit as e:
                assert e.code == 8 and e.code in R.MAP_REJECTED
        R.run = fake(0, ["no shared points"])
        R.check_paths(w, w, w / "frames.json", True)
        R.check_paths(w, w, w / "frames.json", True)
        assert R.NOTES == ["no shared points"], R.NOTES
        R.NOTES.clear()
        R.run = fake(1)   # the check itself failed: a final build goes on and says so
        R.check_paths(w, w, w / "frames.json", True)
        assert len(R.NOTES) == 1 and "staircheck" in R.NOTES[0], R.NOTES
    finally:
        R.run = real
        R.NOTES.clear()


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
