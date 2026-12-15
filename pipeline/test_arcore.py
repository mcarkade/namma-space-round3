"""The phone-tracking check passes a drifting phone over a sound map and stops a folded one; revisits
become loop pairs.  python pipeline/test_arcore.py"""
import json
import tempfile
from pathlib import Path

import numpy as np

import arcore


def corridor(t):
    """Walk 20 m down a corridor at 0.5 m/s, turn round, walk back: camera centres and viewing directions."""
    x = np.where(t < 40, 0.5 * t, 20 - 0.5 * (t - 40))
    pos = np.stack([x, np.full_like(t, 1.3), np.zeros_like(t)], 1)
    look = np.stack([np.where(t < 40, 1.0, -1.0), np.zeros_like(t), np.zeros_like(t)], 1)
    return pos, look


def phone(pos, t, drift_deg_per_10m=1.0):
    """The phone's view of the walk: its own heading and origin, slow heading drift, 1 cm jitter."""
    walked = np.r_[0, np.linalg.norm(np.diff(pos, axis=0), axis=1)].cumsum()
    yaw = 0.7 + np.radians(drift_deg_per_10m) * walked / 10
    rel = pos - pos[0]
    x = np.cos(yaw) * rel[:, 0] + np.sin(yaw) * rel[:, 2]
    z = -np.sin(yaw) * rel[:, 0] + np.cos(yaw) * rel[:, 2]
    return np.stack([x, rel[:, 1], z], 1) + np.random.default_rng(0).normal(0, 0.01, pos.shape) + [2, 0, 5]


def test_sound_map_passes():
    t = np.arange(0, 80, 1 / 3)
    pos, _ = corridor(t)
    scale, found = arcore.compare(t, pos, phone(pos, t))
    assert found == [] and abs(scale - 1) < 0.01, (scale, found)


def test_folded_map_stopped():
    t = np.arange(0, 80, 1 / 3)
    pos, _ = corridor(t)
    folded = pos.copy()
    back = t >= 40
    folded[back, 0] = 20 + 0.5 * (t[back] - 40)   # the walk back laid on as if it carried on
    _, found = arcore.compare(t, folded, phone(pos, t))
    assert found and max(f["metres"] for f in found) > 5, found


def test_untracked_stretch_not_judged():
    t = np.arange(0, 80, 1 / 3)
    pos, _ = corridor(t)
    ph = phone(pos, t)
    ph[(t > 30) & (t < 50)] = np.nan
    _, found = arcore.compare(t, pos, ph)
    assert found == [], found


def test_poses_file_and_loop_pairs():
    t = np.arange(0, 80, 1 / 30)
    pos, look = corridor(t)
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        rows = ["timestamp_ns,tracking_state,failure_reason,tx,ty,tz,qx,qy,qz,qw,fx,fy,cx,cy,width,height"]
        for ti, p, l in zip(t, pos, look):
            h = np.arctan2(-l[0], -l[2])   # turn -Z (ARCore's viewing direction) onto the look
            rows.append(f"{int(ti * 1e9) + 7},TRACKING,NONE,{p[0]},{p[1]},{p[2]},0,{np.sin(h / 2)},0,{np.cos(h / 2)},"
                        "1,1,1,1,4,4")
        (d / "R01_FF_Corridor_poses.csv").write_text("\n".join(rows) + "\n")
        tt, c, lk = arcore.read_poses(d / "R01_FF_Corridor_poses.csv")
        assert np.allclose(lk[0], [1, 0, 0], atol=1e-6) and np.allclose(lk[-1], [-1, 0, 0], atol=1e-6)
        frames = [{"name": f"R01_{i:05d}.jpg", "clip": 1, "time": float(s)} for i, s in enumerate(np.arange(0, 80, 1 / 3))]
        meta = {"videos": [[str(d / "R01_FF_Corridor.mp4")]], "frames": frames}
        pairs = arcore.loop_pairs(meta)
        assert pairs == [], "out and back face opposite ways, so no pairs"
        # Walking backwards on the return keeps the same views.
        meta2 = json.loads(json.dumps(meta))
        def forward_rows(offset):
            return rows[:1] + [f"{int(ti * 1e9) + 7},TRACKING,NONE,{x},1.3,0,0,-0.70710678,0,0.70710678,1,1,1,1,4,4"
                               for ti, x in zip(t, pos[:, 0] + offset)]
        rows2 = forward_rows(0)
        (d / "R01_FF_Corridor_poses.csv").write_text("\n".join(rows2) + "\n")
        pairs = arcore.loop_pairs(meta2)
        assert pairs and all(abs(int(a[4:9]) - int(b[4:9])) >= 24 for a, b in pairs), pairs[:5]

        # A permanent 86 cm shift between two sampled video frames, still marked TRACKING.
        shifted = forward_rows(np.where(t >= 16.7, .86, 0))
        (d / "R02_FF_Room_poses.csv").write_text("\n".join(shifted) + "\n")
        meta2["videos"].append([str(d / "R02_FF_Room.mp4")])
        meta2["frames"] += [dict(f, clip=2, name=f["name"].replace("R01", "R02")) for f in frames]
        assert arcore.loop_pairs(meta2) == pairs
        assert arcore.phone_frames(meta2)[2]["skip_reason"]


if __name__ == "__main__":
    for name, f in list(globals().items()):
        if name.startswith("test_"):
            f()
            print("ok", name)
