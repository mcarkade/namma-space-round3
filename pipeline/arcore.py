"""Phone motion tracking (ARCore poses from the capture app) as a check on the map and a hint for matching.

The capture app writes `<take>_poses.csv` beside `<take>.mp4`: one row per ARCore frame, camera-to-world,
metres, Y up, the camera looking down -Z. Each take has its own reference. Reject discontinuous phone
paths before sampling them at the video frame times. ARCore can drift on long walks or lose tracking in a blank
corridor, so its poses are never the answer, only:

  * a check: over every few seconds of a take, the mapped camera must move as the phone did. A fold moves
    the mapped camera tens of metres while the phone walks two, and a bend turns the map where the phone
    went straight. Drift barely changes what happens within a few seconds, so the check stays strict
    where ARCore is good. Also the scale: the phone's metres against the tape-scaled map's.
  * a matching hint: frames of one take that the phone saw at the same place, facing the same way, but
    far apart in time (the walk back down a corridor) become candidate pairs, so the mapper gets the
    right loop closures instead of guessing from look-alike images.

    python pipeline/arcore.py --scene work/runs/x/sfm/scene --frames-json work/runs/x/frames.json --out work/runs/x/arcore_check.json
"""
import argparse
import csv
import sys
from pathlib import Path

import numpy as np

from common import log, read_json, write_json

MAX_GAP = 0.25          # s between tracked rows that still interpolates
MAX_SPEED = 3.0         # m/s between tracked samples on a filming walk
WINDOWS = (2.0, 5.0, 15.0)   # s over which mapped and phone motion are compared
TOLERANCE = 0.30        # m, plus SLACK of the distance walked in the window
SLACK = 0.06
NEIGHBOURHOOD = 10.0    # s either side of a window over which the phone's heading is fitted
SCALE_LIMIT = 0.05      # the map's metres may differ from the phone's by this much
MIN_TRACKED = 0.5       # fraction of a take's frames with a phone pose for the take to be checked
DISAGREE = 4            # exit code, the same as the fold check: do not train on this map


def poses_csv(video):
    video = Path(video)
    return video.with_name(video.stem + "_poses.csv")


def video_seconds(timestamp_ns, first_pose_ns):
    return (int(timestamp_ns) - int(first_pose_ns)) / 1e9


def tracking_jumps(t, centres):
    """Use original tracked samples. Resampling can hide an abrupt change of coordinates."""
    steps = np.linalg.norm(np.diff(centres, axis=0), axis=1)
    dt = np.diff(t)
    jumps = np.flatnonzero(steps > MAX_SPEED * np.maximum(dt, .001))
    if not len(jumps):
        return 0, None
    i = jumps[steps[jumps].argmax()]
    return len(jumps), dict(from_s=round(float(t[i]), 3), step_m=round(float(steps[i]), 3),
                            dt_ms=round(float(dt[i]) * 1000, 2))


def read_poses(path):
    """Tracked rows of one take: times (s from the take's first row), camera centres and viewing directions."""
    t, c, look = [], [], []
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return np.zeros(0), np.zeros((0, 3)), np.zeros((0, 3))
    t0 = int(rows[0]["timestamp_ns"])
    for r in rows:
        if r["tracking_state"] != "TRACKING":
            continue
        q = np.array([float(r[k]) for k in ("qx", "qy", "qz", "qw")])
        t.append(video_seconds(r["timestamp_ns"], t0))
        c.append([float(r[k]) for k in ("tx", "ty", "tz")])
        look.append(-rotate(q, [0.0, 0.0, 1.0]))
    return np.array(t), np.array(c).reshape(-1, 3), np.array(look).reshape(-1, 3)


def rotate(q, v):
    """Rotate v by the unit quaternion q = (x, y, z, w)."""
    u, w = np.asarray(q[:3]), q[3]
    v = np.asarray(v, float)
    return 2 * (u @ v) * u + (w * w - u @ u) * v + 2 * w * np.cross(u, v)


def at(t, values, times):
    """values (rows at times t) at the given times; NaN where the phone was not tracking."""
    out = np.full((len(times), values.shape[1]), np.nan)
    if len(t) < 2:
        return out
    j = np.clip(np.searchsorted(t, times), 1, len(t) - 1)
    t0, t1 = t[j - 1], t[j]
    ok = (times >= t[0]) & (times <= t[-1]) & (t1 - t0 <= MAX_GAP)
    a = ((times - t0) / np.maximum(t1 - t0, 1e-9))[:, None]
    out[ok] = ((1 - a) * values[j - 1] + a * values[j])[ok]
    return out


def fit_yaw(src, dst):
    """Scale, yaw about +Y and shift taking src points onto dst (both Y up), least squares."""
    ms, md = src.mean(0), dst.mean(0)
    a, b = src - ms, dst - md
    # Yaw only: both worlds are levelled to gravity, so a free 3D rotation would only fit noise.
    sxz = (a[:, [0, 2]] * b[:, [0, 2]]).sum()
    cross = (a[:, 2] * b[:, 0] - a[:, 0] * b[:, 2]).sum()
    yaw = np.arctan2(cross, sxz)
    R = np.array([[np.cos(yaw), 0, np.sin(yaw)], [0, 1, 0], [-np.sin(yaw), 0, np.cos(yaw)]])
    ra = a @ R.T
    s = (ra * b).sum() / max((ra * ra).sum(), 1e-12)
    return s, R, md - s * ms @ R.T


def compare(t, mapped, phone):
    """Disagreements between the mapped camera path and the phone's over the WINDOWS, for one take.

    mapped and phone are camera centres at times t (phone NaN where untracked). The map is fitted to the
    phone with a scale, a yaw and a shift, trimming the worst tenth so a fold does not drag the fit."""
    ok = ~np.isnan(phone).any(1)
    if ok.sum() < 10:
        return None, []
    keep = ok.copy()
    for _ in range(3):
        s, R, sh = fit_yaw(mapped[keep], phone[keep])
        err = np.linalg.norm(s * mapped @ R.T + sh - phone, axis=1)
        cut = np.nanquantile(err[ok], 0.9)
        keep = ok & (err <= cut)
    found = []
    for w in WINDOWS:
        j = np.searchsorted(t, t + w)
        for i in range(len(t)):
            k = j[i]
            if k >= len(t) or not (ok[i] and ok[k]) or t[k] - t[i] > 1.5 * w:
                continue
            # ARCore's heading drifts slowly, so the heading is fitted again around each window; the scale
            # stays the take's own, which is checked separately.
            near = keep & (t >= t[i] - NEIGHBOURHOOD) & (t <= t[k] + NEIGHBOURHOOD)
            Rw = fit_yaw(mapped[near], phone[near])[1] if near.sum() >= 10 else R
            walked = np.linalg.norm(np.diff(phone[i:k + 1][ok[i:k + 1]], axis=0), axis=1).sum()
            off = float(np.linalg.norm(s * (mapped[k] - mapped[i]) @ Rw.T - (phone[k] - phone[i])))
            if off > TOLERANCE + SLACK * walked:
                found.append({"window_s": w, "from_s": round(float(t[i]), 1), "to_s": round(float(t[k]), 1),
                              "metres": round(off, 2), "phone_walked_m": round(float(walked), 1)})
    return float(s), merge(found)


def merge(found):
    """One entry per stretch: overlapping disagreements become the largest of them."""
    out = []
    for p in sorted(found, key=lambda p: (p["from_s"], -p["metres"])):
        if out and p["from_s"] <= out[-1]["to_s"]:
            q = out[-1]
            q["to_s"] = max(q["to_s"], p["to_s"])
            if p["metres"] > q["metres"]:
                q.update(metres=p["metres"], window_s=p["window_s"], phone_walked_m=p["phone_walked_m"])
        else:
            out.append(dict(p))
    return out


def phone_frames(meta):
    """Per take with a poses file: frame names, frame times, phone centres and viewing directions at them."""
    takes = {}
    for f in meta["frames"]:
        takes.setdefault(f["clip"], []).append((f["time"], f["name"]))
    out = {}
    for clip, rows in takes.items():
        path = poses_csv(meta["videos"][clip - 1][0])
        if not path.exists():
            continue
        rows.sort()
        times = np.array([r[0] for r in rows])
        t, c, look = read_poses(path)
        count, _ = tracking_jumps(t, c)
        if count:
            out[clip] = {"poses": path.name, "names": [r[1] for r in rows],
                         "skip_reason": f"{count} tracking jump(s) above {MAX_SPEED} m/s"}
            continue
        out[clip] = {"names": [r[1] for r in rows], "times": times,
                     "centres": at(t, c, times), "looks": at(t, look, times), "poses": path.name}
    return out


def check(scene, frames_json):
    import pycolmap
    meta = read_json(frames_json)
    rec = pycolmap.Reconstruction(scene / "sparse")
    centre = {im.name: im.projection_center() for im in rec.images.values() if im.has_pose}
    report = {"takes": [], "problems": []}
    for clip, p in sorted(phone_frames(meta).items()):
        video = Path(meta["videos"][clip - 1][0]).name
        if "skip_reason" in p:
            report["takes"].append(dict(video=video, poses=p["poses"], frames=len(p["names"]),
                                        checked=False, skip_reason=p["skip_reason"]))
            continue
        idx = [i for i, n in enumerate(p["names"]) if n in centre and not np.isnan(p["centres"][i]).any()]
        tracked = float((~np.isnan(p["centres"]).any(1)).mean()) if len(p["names"]) else 0.0
        entry = {"video": video, "poses": p["poses"], "frames": len(p["names"]), "placed": len(idx),
                 "phone_tracked": round(tracked, 3)}
        if tracked < MIN_TRACKED or len(idx) < 10:
            entry["checked"] = False
            report["takes"].append(entry)
            continue
        t = p["times"][idx]
        mapped = np.array([centre[p["names"][i]] for i in idx])
        scale, found = compare(t, mapped, p["centres"][idx])
        entry.update(checked=True, phone_metres_per_map_metre=round(scale, 4))
        report["takes"].append(entry)
        report["problems"] += [{"video": video, "kind": "disagrees", **f} for f in found]
        if abs(scale - 1) > SCALE_LIMIT:
            report["problems"].append({"video": video, "kind": "scale", "phone_metres_per_map_metre": round(scale, 4)})
    return report


def loop_pairs(meta, radius=2.0, min_dt=8.0, max_angle=60.0, per_frame=5):
    """Frame pairs of one take that the phone saw within radius metres and max_angle of each other, at
    least min_dt seconds apart: the revisits a walk makes, for the matcher to check."""
    pairs = set()
    cos = np.cos(np.radians(max_angle))
    for p in phone_frames(meta).values():
        if "skip_reason" in p:
            continue
        c, look, t, names = p["centres"], p["looks"], p["times"], p["names"]
        ok = np.flatnonzero(~np.isnan(c).any(1))
        for a in ok:
            d = np.linalg.norm(c[ok] - c[a], axis=1)
            near = ok[(d < radius) & (np.abs(t[ok] - t[a]) >= min_dt) & (look[ok] @ look[a] > cos)]
            for b in near[np.argsort(np.linalg.norm(c[near] - c[a], axis=1))][:per_frame]:
                pairs.add(tuple(sorted((names[a], names[b]))))
    return sorted(pairs)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scene", type=Path, required=True)
    ap.add_argument("--frames-json", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    report = check(args.scene, args.frames_json)
    write_json(args.out, report)
    if not report["takes"]:
        log("No phone poses beside the videos; nothing to check")
        return
    for e in report["takes"]:
        if e["checked"]:
            log(f"{e['video']}: phone tracked {100 * e['phone_tracked']:.0f}% of frames, "
                f"{e['phone_metres_per_map_metre']:.3f} phone metres per map metre")
        elif "skip_reason" in e:
            log(f"{e['video']}: ignored phone positions ({e['skip_reason']})")
        else:
            log(f"{e['video']}: not checked (phone tracked {100 * e['phone_tracked']:.0f}% of frames, {e['placed']} placed)")
    for p in report["problems"]:
        if p["kind"] == "scale":
            log(f"{p['video']}: the map's scale is off the phone's by {100 * (p['phone_metres_per_map_metre'] - 1):+.1f}%")
        else:
            log(f"{p['video']}: from {p['from_s']} s to {p['to_s']} s the map moves {p['metres']} m differently "
                f"from the phone (which walked {p['phone_walked_m']} m)")
    if report["problems"]:
        log("The map disagrees with the phone's own tracking. Not training on this map.")
        sys.exit(DISAGREE)
    log(f"Phone paths checked: {sum(e['checked'] for e in report['takes'])} of {len(report['takes'])}")


if __name__ == "__main__":
    main()
