"""python pipeline/test_stepped.py

A synthetic raked auditorium runs through align.py and scale.py on a fake pycolmap. The walk starts on the
level front aisle, climbs the side aisles to the back and returns to the front several times. The model is
put in an arbitrary frame and size first, as structure from motion would leave it.
"""
import contextlib
import copy
import io
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np


class Rotation3d:
    def __init__(self, m):
        self.m = np.asarray(m, float)

    def matrix(self):
        return self.m


class Sim3d:
    def __init__(self, s, rot, t):
        self.s, self.R, self.t = float(s), rot.m, np.asarray(t, float)


class Image:
    has_pose = True

    def __init__(self, image_id, name, R_cw, centre):
        self.image_id, self.name, self.R, self.centre = image_id, name, R_cw, centre

    def projection_center(self):
        return self.centre.copy()

    def cam_from_world(self):
        return SimpleNamespace(rotation=Rotation3d(self.R))


STORE = {}


class Reconstruction:
    def __init__(self, path):
        self.images, self.points3D = copy.deepcopy(STORE[str(path)])

    def transform(self, sim):
        for im in self.images.values():
            im.centre, im.R = sim.s * sim.R @ im.centre + sim.t, im.R @ sim.R.T
        for p in self.points3D.values():
            p.xyz = sim.s * sim.R @ p.xyz + sim.t

    def write(self, path):
        STORE[str(path)] = copy.deepcopy((self.images, self.points3D))


sys.modules["pycolmap"] = SimpleNamespace(Reconstruction=Reconstruction, Sim3d=Sim3d, Rotation3d=Rotation3d)
import align  # noqa: E402
import scale  # noqa: E402
import stepped  # noqa: E402

CAM_H = 1.40
FPS = 3


def floor_y(x, z, raked=True):
    """Front aisle at 0 for z < 3, then 15 rows 0.9 m deep rising 0.25 m each, then a level back aisle."""
    if not raked:
        return np.zeros_like(np.asarray(z, float))
    z = np.asarray(z, float)
    return np.where(z < 3, 0.0, 0.25 * np.minimum(np.floor((z - 3) / 0.9) + 1, 15))


def surfaces(raked, rng):
    """Floor, stage, seats, risers and walls of the hall."""
    n = 16000
    x, z = rng.uniform(-7.4, 7.4, n), rng.uniform(0, 18.5, n)
    parts = [np.stack([x, floor_y(x, z, raked), z], 1)]
    x, z = rng.uniform(-7, 7, 1500), rng.uniform(-4, 0, 1500)
    parts.append(np.stack([x, np.full(1500, 0.9), z], 1))
    x, y = rng.uniform(-7, 7, 800), rng.uniform(0, 0.9, 800)
    parts.append(np.stack([x, y, np.zeros(800)], 1))
    if raked:
        for k in range(15):
            fy, z0 = 0.25 * (k + 1), 3 + 0.9 * k
            x = rng.uniform(-5.5, 5.5, 300)
            parts.append(np.stack([x, fy + rng.uniform(0.45, 0.95, 300), np.full(300, z0 + 0.75)], 1))
            parts.append(np.stack([x, np.full(300, fy + 0.45), z0 + rng.uniform(0.3, 0.75, 300)], 1))
            parts.append(np.stack([rng.uniform(-7.4, 7.4, 100), fy - rng.uniform(0, 0.25, 100), np.full(100, z0)], 1))
    for side in (-7.5, 7.5):
        z = rng.uniform(0, 18.5, 3000)
        y = floor_y(0, z, raked) + rng.uniform(0, 6, 3000)
        parts.append(np.stack([np.full(3000, side), y, z], 1))
    x = rng.uniform(-7.5, 7.5, 1500)
    parts.append(np.stack([x, floor_y(0, 18.5, raked) + rng.uniform(0, 3, 1500), np.full(1500, 18.5)], 1))
    parts.append(np.stack([x, rng.uniform(0.9, 7, 1500), np.full(1500, -4.0)], 1))
    p = np.concatenate(parts)
    return p + rng.normal(0, 0.01, p.shape)


# Each video: blocks of (start s, end s, waypoints in plan). The user's level stretches are the blocks on the
# front aisle (z < 3): V05 0-18, 75-98 and 150-167 s; V06 0-16 and 69-86 s.
UP_AND_BACK = [(6, 1.5), (6.3, 3), (6.3, 17.5), (-6.3, 17.5), (-6.3, 3), (-6, 2)]
WALKS = {
    "V05": [(0, 18, [(-6, 1.5), (6, 1.5)]), (18, 75, UP_AND_BACK), (75, 98, [(-6, 2), (6, 2)]),
            (98, 150, [(6, 2), (6.3, 3), (6.3, 17.5), (6.3, 3), (6, 1)]), (150, 167, [(6, 1), (-6, 1)])],
    "V06": [(0, 16, [(-6, 1.2), (6, 1.2)]), (16, 69, [(6, 1.2), *UP_AND_BACK[1:-1], (-6, 2.2)]),
            (69, 86, [(-6, 2.2), (6, 2.2)])],
}
LEVEL = [{"video": "V05", "from_s": 0, "to_s": 18}, {"video": "V05", "from_s": 75, "to_s": 98},
         {"video": "V05", "from_s": 150, "to_s": 167}, {"video": "V06", "from_s": 0, "to_s": 16},
         {"video": "V06", "from_s": 69, "to_s": 86}]


def along(points, u):
    """Plan position a fraction u of the way along a polyline, by length."""
    points = np.asarray(points, float)
    seg = np.r_[0, np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]
    s = u * seg[-1]
    return np.array([np.interp(s, seg, points[:, 0]), np.interp(s, seg, points[:, 1])])


def walk(blocks, raked, rng, roll_bias):
    """(time, centre, cam_from_world) at FPS. Phone at CAM_H over the steps, looking around, rolled by
    roll_bias degrees on average as a hand holds it."""
    out = []
    end = blocks[-1][1]
    for t in np.arange(0, end, 1 / FPS):
        a, b, pts = next(blk for blk in blocks if blk[0] <= t < blk[1])
        xz, ahead = along(pts, (t - a) / (b - a)), along(pts, min(1, (t - a + 0.5) / (b - a)))
        y = np.mean([floor_y(xz[0], xz[1] + d, raked) for d in (-0.3, 0, 0.3)]) + CAM_H + 0.03 * np.sin(5 * t)
        yaw = np.arctan2(*(ahead - xz + 1e-6)) + np.radians(35) * np.sin(0.4 * t)
        pitch = np.radians(-8 + 8 * np.sin(0.23 * t))
        roll = np.radians(roll_bias + rng.normal(0, 1.5))
        f = np.array([np.sin(yaw) * np.cos(pitch), np.sin(pitch), np.cos(yaw) * np.cos(pitch)])
        r = np.cross(f, [0, 1, 0])
        r /= np.linalg.norm(r)
        d = np.cross(f, r)
        r, d = np.cos(roll) * r + np.sin(roll) * d, np.cos(roll) * d - np.sin(roll) * r
        out.append((round(float(t), 3), np.array([xz[0], y, xz[1]]), np.stack([r, d, f])))
    return out


def scene(raked=True, seed=0, roll_bias=1.5):
    """A model folder of the hall in an arbitrary similarity frame, its frames.json and the true camera centres."""
    rng = np.random.default_rng(seed)
    axis = np.array([0.4, 1.1, -0.3])
    k = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]]) / np.linalg.norm(axis)
    th = np.linalg.norm(axis)
    Q = np.eye(3) + np.sin(th) * k + (1 - np.cos(th)) * k @ k
    s0, T = 0.37, np.array([2.0, -1.0, 5.0])
    d = Path(tempfile.mkdtemp())
    images, frames, truth = {}, [], {}
    for clip, (video, blocks) in enumerate(WALKS.items(), 1):
        for i, (t, c, R_cw) in enumerate(walk(blocks, raked, rng, roll_bias)):
            name = f"c{clip:02d}_{i:05d}.jpg"
            images[len(images) + 1] = Image(len(images) + 1, name, R_cw @ Q.T, s0 * Q @ c + T)
            frames.append({"name": name, "clip": clip, "time": t, "folder": "floor3"})
            truth[name] = c
    pts = surfaces(raked, rng)
    track = SimpleNamespace(elements=[SimpleNamespace(image_id=1)])
    points = {j: SimpleNamespace(xyz=s0 * Q @ p + T, track=track) for j, p in enumerate(pts)}
    (d / "sparse").mkdir()
    STORE[str(d / "sparse")] = (images, points)
    (d / "frames.json").write_text(json.dumps({"videos": [[f"/footage/{v}.mp4", 1] for v in WALKS], "frames": frames}))
    return d, truth


def survey(d, level_ranges=None, name="measurements.json"):
    meas = {"floor_names": {"SF": "Auditorium level"}, "camera_height_cm": 140, "stairs": []}
    if level_ranges is not None:
        meas["stepped_floor"] = {"level_ranges": level_ranges}
    (d / name).write_text(json.dumps(meas))
    return d / name


def run(module, *args):
    sys.argv = [module.__name__, *map(str, args)]
    with contextlib.redirect_stdout(io.StringIO()):
        module.main()


def build(d, meas, stepped_align=True):
    """align then scale as run.py calls them, the measurements added to align when the survey has level stretches."""
    extra = ["--measurements", meas] if stepped_align else []
    run(align, "--scene", d, "--camera-height", 1.30, "--frames-json", d / "frames.json", "--levels-from-cameras", *extra)
    run(scale, "--scene", d, "--frames-json", d / "frames.json", "--measurements", meas)


def errors(d, truth):
    """Height error rms in metres (tilt or level offset shows here), scale error in % and tilt in degrees."""
    rec = Reconstruction(d / "sparse")
    names = sorted(truth)
    got = np.array([im.centre for im in sorted(rec.images.values(), key=lambda im: im.name)])
    want = np.array([truth[n] for n in names])
    a, b = want - want.mean(0), got - got.mean(0)
    u, _, vt = np.linalg.svd(b.T @ a)
    tilt = np.degrees(np.arccos(np.clip((u @ vt)[1, 1], -1, 1)))
    return (float(np.sqrt(np.mean((got[:, 1] - want[:, 1]) ** 2))), 100 * (np.linalg.norm(b) / np.linalg.norm(a) - 1),
            float(tilt))


def test_raked_hall_with_level_stretches():
    d, truth = scene(roll_bias=3)
    build(d, survey(d), stepped_align=False)
    base_dy, base_scale, base_tilt = errors(d, truth)

    d, truth = scene(roll_bias=3)
    original = np.array([im.centre.copy() for im in Reconstruction(d / "sparse").images.values()])
    build(d, survey(d, LEVEL))
    dy, scale_err, tilt = errors(d, truth)
    alignment = json.loads((d / "alignment.json").read_text())
    predicted = alignment["scale_to_metres"] * original @ np.asarray(alignment["rotation"]).T + alignment["translation"]
    actual = np.array([im.centre for im in Reconstruction(d / "sparse").images.values()])
    np.testing.assert_allclose(actual, predicted, atol=1.e-7)
    info = alignment["stepped_floor"]
    print(f"  default: tilt {base_tilt:.1f} deg, heights off by {base_dy:.2f} m rms, scale {base_scale:+.1f}%; "
          f"level stretches: tilt {tilt:.2f} deg, {dy:.3f} m rms, scale {scale_err:+.2f}%; "
          f"floor patch was {info['floor_tilt_deg']} deg from the camera estimate")
    assert base_tilt > 5 and base_dy > 0.3, "the synthetic hall no longer shows the raked-floor failure"
    assert tilt < 0.2 and dy < 0.03 and abs(scale_err) < 1.5, (tilt, dy, scale_err)
    assert info["used"] and info["up_from"] == "floor under the level stretches" and not info["warnings"], info
    frames = json.loads((d / "frames.json").read_text())["frames"]
    inside = [f for f in frames if any(f"V0{f['clip'] + 4}" == r["video"] and r["from_s"] <= f["time"] <= r["to_s"]
                                       for r in LEVEL)]
    assert info["reference_frames"] == len(inside) > 250, info
    assert all(abs(r["offset_m"]) < 0.05 for r in info["ranges"]), info
    sc = json.loads((d / "scale.json").read_text())
    assert sc["stepped_floor"]["measured_from_level_stretches"] == ["Auditorium level"], sc
    assert abs(sc["camera_height_m"]["Auditorium level"] - CAM_H) < 0.01, sc
    floors = json.loads((d / "alignment.json").read_text())["floors"]
    assert len(floors) == 1 and floors[0]["y"] == 0 and floors[0]["cameras"] == len(truth), floors


def test_a_stretch_on_the_steps_is_reported():
    d, _ = scene(seed=1)
    wrong = [*LEVEL[:2], {"video": "V05", "from_s": 30, "to_s": 45}]   # on the side aisle
    run(align, "--scene", d, "--camera-height", 1.30, "--frames-json", d / "frames.json", "--levels-from-cameras",
        "--measurements", survey(d, wrong))
    warnings = json.loads((d / "alignment.json").read_text())["stepped_floor"]["warnings"]
    assert any("V05 30-45 s" in w and "same level floor" in w for w in warnings), warnings


def test_flat_floor_unchanged_without_level_stretches():
    out = []
    for with_survey in (False, True):
        d, _ = scene(raked=False, seed=2)
        args = ["--measurements", survey(d)] if with_survey else []
        run(align, "--scene", d, "--camera-height", 1.30, "--frames-json", d / "frames.json", "--levels-from-cameras", *args)
        out.append((d / "alignment.json").read_text())
    assert out[0] == out[1]


def test_too_few_placed_frames_falls_back():
    d, _ = scene(raked=False, seed=3)
    run(align, "--scene", d, "--camera-height", 1.30, "--frames-json", d / "frames.json", "--levels-from-cameras",
        "--measurements", survey(d, [{"video": "V06.mp4", "from_s": 85, "to_s": 90}]))
    info = json.loads((d / "alignment.json").read_text())["stepped_floor"]
    assert info == {"used": False, "reason": "only 3 placed frames in the level stretches"}, info


def test_a_mistyped_video_keeps_the_default_and_says_so():
    d, _ = scene(raked=False, seed=6)
    build(d, survey(d, [{"video": "V5", "from_s": 0, "to_s": 18}]))
    for f in ("alignment.json", "scale.json"):
        info = json.loads((d / f).read_text())["stepped_floor"]
        assert not info["used"] and "V5" in info["reason"], (f, info)


def test_survey_entries_are_checked():
    for bad in ({}, {"level_ranges": []}, {"level_ranges": [{"video": "V05", "from_s": 18, "to_s": 0}]},
                {"level_ranges": [{"video": "", "from_s": 0, "to_s": 1}]},
                {"level_ranges": [{"video": "V05", "from_s": True, "to_s": 3}]}):
        try:
            stepped.level_ranges({"stepped_floor": bad})
        except ValueError:
            continue
        raise AssertionError(bad)
    assert stepped.level_ranges({}) is None
    meta = {"videos": [["C:\\footage\\V05.MP4", 1]], "frames": [{"name": "a", "clip": 1, "time": 3.0}]}
    assert stepped.reference_frames([{"video": "v05.mp4", "from_s": 0, "to_s": 3}], meta) == [["a"]]
    try:
        stepped.reference_frames([{"video": "V07", "from_s": 0, "to_s": 3}], meta)
        raise AssertionError("unknown video accepted")
    except ValueError as e:
        assert "V07" in str(e) and "V05.MP4" in str(e)


def test_up_from_cameras_alone_without_a_wide_floor():
    """With the floor under the stretches too sparse to use, up comes from the sideways axes and the stretches."""
    d, truth = scene(roll_bias=0, seed=5)
    images, points = STORE[str(d / "sparse")]
    STORE[str(d / "sparse")] = images, dict(list(points.items())[::40])
    build(d, survey(d, LEVEL))
    info = json.loads((d / "alignment.json").read_text())["stepped_floor"]
    assert info["up_from"] == "sideways axes and level stretches" and info["floor_tilt_deg"] is None, info
    assert errors(d, truth)[2] < 0.2


def test_up_from_a_straight_walk_without_turns():
    """Walking one way along a level aisle: the sideways axes alone leave up undecided about the walk direction."""
    rng = np.random.default_rng(4)
    tilt = np.radians(12)
    true_up = np.array([0, np.cos(tilt), np.sin(tilt)])
    walk_dir = np.cross(true_up, [1, 0, 0])
    side = np.cross(walk_dir, true_up)
    down = -true_up
    rots = np.array([np.stack([side, down, walk_dir])] * 50) + rng.normal(0, 0.01, (50, 3, 3))
    track = np.outer(np.linspace(0, 10, 50), walk_dir) + rng.normal(0, 0.03, (50, 3))
    assert np.degrees(np.arccos(stepped.up(rots, [track]) @ true_up)) < 1


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
