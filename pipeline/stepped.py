"""Level stretches of a raked or stepped floor, used by align.py and scale.py when the survey names them.

On a raked auditorium the walk climbs the aisles, so the cameras of one floor do not lie in one plane and
the floor under them is not one level. align.py would then tilt up towards the rake, and both scripts
would measure the camera height against whichever seating tier is under the median camera. The survey
can name the stretches of video where the walker was on the level floor at the front, the floor where
camera_height_cm was taped:

    "stepped_floor": {"level_ranges": [{"video": "R05_SF_Hall", "from_s": 0, "to_s": 18}, ...]}

video is the file name or its stem; times are seconds on that video's own clock. Those frames become the
floor's reference: its level, its camera plane and its scale. Up comes from every frame's sideways axis
(horizontal when the phone is held level) together with each level stretch (horizontal by definition),
then from the floor under the level stretches when that floor is a wide, well-populated patch that agrees.
Without the entry nothing changes.
"""
import re

import numpy as np

MIN_FRAMES = 10          # placed frames in the level stretches below which the entry is not used
RANGE_OFFSET_M = 0.15    # a stretch whose cameras sit this far from the others is probably not on the level
RANGE_SPREAD_M = 0.10    # camera height spread within one stretch that suggests it includes steps
SIDE_TILT_DEG = 5.0      # rms tilt of the sideways axes that means the phone was not held level
FLOOR_TILT_DEG = 3.0     # the floor under the level stretches refines up only within this angle
FLOOR_POINTS = 200       # and only with this many points
FLOOR_WIDTH = 0.8        # spread over at least this many camera heights across its narrow side


def level_ranges(meas):
    """The survey's level stretches, or None when it has no stepped_floor entry. Raises ValueError."""
    entry = meas.get("stepped_floor")
    if entry is None:
        return None
    ranges = entry.get("level_ranges") if isinstance(entry, dict) else None
    if not isinstance(ranges, list) or not ranges:
        raise ValueError("stepped_floor needs level_ranges: a list of {video, from_s, to_s} "
                         "for the stretches walked on the level floor where camera_height_cm was taped.")
    out = []
    for r in ranges:
        times = [r.get(k) for k in ("from_s", "to_s")] if isinstance(r, dict) else []
        if not (isinstance(r, dict) and isinstance(r.get("video"), str) and r["video"].strip()
                and all(isinstance(t, (int, float)) and not isinstance(t, bool) and np.isfinite(t) for t in times)
                and 0 <= times[0] < times[1]):
            raise ValueError(f"stepped_floor level range {r!r}: give video (file name or stem) and from_s < to_s in seconds.")
        out.append({"video": r["video"].strip(), "from_s": float(times[0]), "to_s": float(times[1])})
    return out


def reference_frames(ranges, frames_meta):
    """Names of the frames inside each level range, by the clip clock frames.py records."""
    names = [re.split(r"[\\/]", str(v[0]))[-1] for v in frames_meta["videos"]]
    keys = [{n.lower(), n.rsplit(".", 1)[0].lower()} for n in names]
    unknown = sorted({r["video"] for r in ranges if not any(r["video"].lower() in k for k in keys)})
    if unknown:
        raise ValueError(f"stepped_floor names videos that are not in this run: {', '.join(unknown)}. "
                         f"The run has: {', '.join(names)}.")
    return [[f["name"] for f in frames_meta["frames"]
             if r["video"].lower() in keys[f["clip"] - 1] and r["from_s"] <= f["time"] <= r["to_s"]]
            for r in ranges]


def up(rots, tracks):
    """World up as the direction most nearly at right angles to every frame's sideways axis and to every
    level track. The two sets carry equal weight; a straight track constrains only its own direction.
    rots: cam_from_world rotation matrices; tracks: camera centres of each level stretch."""
    side = rots[:, 0, :]
    m = side.T @ side / len(side)
    level = sum(((t - t.mean(0)).T @ (t - t.mean(0)) for t in tracks if len(t) >= 3), np.zeros((3, 3)))
    if np.trace(level) > 0:
        m = m + level / np.trace(level)
    u = np.linalg.eigh(m)[1][:, 0]
    return u if u @ -rots[:, 1, :].mean(0) > 0 else -u


def floor_normal(pts, cams, floors, unit_h):
    """Upward normal of the floor points under the given cameras (heights along +Y, model units), or None
    when they are too few or a strip too narrow to fix the tilt across it."""
    sel = np.zeros(len(pts), bool)
    for c, f in zip(cams, floors):
        sel |= ((pts[:, 0] - c[0]) ** 2 + (pts[:, 2] - c[2]) ** 2 < (0.6 * unit_h) ** 2) & (np.abs(pts[:, 1] - f) < 0.05 * unit_h)
    q = pts[sel]
    if len(q) < FLOOR_POINTS:
        return None
    q = q - q.mean(0)
    plan = q[:, [0, 2]] @ np.linalg.svd(q[:, [0, 2]], full_matrices=False)[2][1]
    if np.ptp(np.percentile(plan, [5, 95])) < FLOOR_WIDTH * unit_h:
        return None
    n = np.linalg.svd(q, full_matrices=False)[2][2]
    return n if n[1] > 0 else -n


def tilt_deg(n):
    return float(np.degrees(np.arccos(np.clip(n[1], -1, 1))))


def report(ranges, groups, cam_y, side_dot, tilt, refined):
    """Residuals in the aligned frame, in metres and degrees, with warnings worded for the report.
    groups: per range, indices of its placed frames; cam_y: aligned camera heights;
    side_dot: each frame's sideways axis dotted with the chosen up;
    tilt: degrees between the floor under the stretches and the camera estimate, or None; refined: up taken from it."""
    used = [g for g in groups if len(g) >= 3]
    ref_y = float(np.median(cam_y[np.concatenate(used)])) if used else float("nan")
    rows, warnings = [], []
    for r, g in zip(ranges, groups):
        label = f"{r['video']} {r['from_s']:g}-{r['to_s']:g} s"
        row = {**r, "frames": len(g)}
        if len(g) < 3:
            warnings.append(f"{label}: {len(g)} placed frames, not used.")
        else:
            row["offset_m"] = round(float(np.median(cam_y[g]) - ref_y), 3)
            row["spread_m"] = round(float(np.std(cam_y[g])), 3)
            if abs(row["offset_m"]) > RANGE_OFFSET_M:
                warnings.append(f"{label}: cameras {row['offset_m']:+.2f} m from the other level stretches. "
                                "Check that it was walked on the same level floor.")
            if row["spread_m"] > RANGE_SPREAD_M:
                warnings.append(f"{label}: camera height varies by {row['spread_m']:.2f} m. It may include steps.")
        rows.append(row)
    side = float(np.degrees(np.sqrt(np.mean(np.arcsin(np.clip(side_dot, -1, 1)) ** 2))))
    if side > SIDE_TILT_DEG:
        warnings.append(f"The phone's sideways axis tilts {side:.1f} degrees rms; up may be off.")
    if tilt is not None and not refined:
        warnings.append(f"The floor under the level stretches tilts {tilt:.1f} degrees against the cameras; "
                        "up kept from the cameras.")
    return {"used": True, "reference_frames": int(sum(len(g) for g in used)), "ranges": rows,
            "up_from": "floor under the level stretches" if refined else "sideways axes and level stretches",
            "sideways_tilt_rms_deg": round(side, 2),
            "floor_tilt_deg": None if tilt is None else round(tilt, 2), "warnings": warnings}
