"""Stop a map in which one staircase was built twice: the walk up and the walk down placed side by side.

Every camera path can be smooth and every floor at the right height while the two takes of a staircase sit
a metre apart. The walkable map then finds flat floor where the first steps should be, and nobody can climb.
Each staircase filmed in both directions (same floors, same letter, such as stairs2-3 and stairs3-2) is
compared with itself. Different letters are different staircases and are never compared.

  * Landmarks: the middle of each take's path over the half-landing, and its position on the flight below and
    the flight above, at the same heights. The distance between the takes is the average shift over the
    three. One walker keeping left and the other right moves the two flights of a turning staircase in
    opposite directions, so that cancels; a misplaced take moves all three the same way.
  * Surfaces: takes further apart than MAX_APART may still be right, on a wide straight staircase walked on
    both sides. They pass if the steps and walls each take saw already lie on each other, and lie on
    each other better than after moving one take back by the measured distance.
  * Shared 3D points are reported. None is a warning, not a rejection: good maps have had as few as 4 and a
    badly folded one 85.

Writes stair_check.json. Exits with code 8 if a staircase is built twice. A staircase filmed one way only, or
with too few placed frames to compare, is never a reason to reject.

    python pipeline/staircheck.py --scene work/runs/office/sfm/scene --frames-json work/runs/office/frames.json \
        --out work/runs/office/stair_check.json
"""
import argparse
import sys
from pathlib import Path

import numpy as np

from common import log, read_json, write_json
from folders import parse, staircase

MAX_APART = 0.5       # m between the takes; four good hostel maps had 0.13-0.22, four bad ones 1.17 and more
PARTS = {"lower flight": (0.15, 0.35), "half-landing": (0.35, 0.65), "upper flight": (0.65, 0.85)}  # of the rise
MIN_FRAMES = 3        # placed frames of a take in each part
SAME_SURFACE = 0.06   # m between points of the two takes that count as one surface
SURFACES_AGREE = 0.2  # share of one take's points on the other's surfaces; good maps 0.27-0.63, bad ones 0.12 at most
NEAR_STAIRS = 3.0     # m from the cameras on the stairs; further points belong to the corridors
DOUBLED = 8           # exit code


def landmarks(pos, lower, upper):
    """Plan position (x, z) of a take on each part of the stairs, or None with too few frames.
    lower, upper: camera heights on the two floors."""
    h = (pos[:, 1] - lower) / (upper - lower)
    out = []
    for name, (a, b) in PARTS.items():
        part = pos[(h >= a) & (h < b)][:, [0, 2]]
        if len(part) < MIN_FRAMES:
            return None
        # Where the walker paused would pull an average of the landing towards that spot; its middle stays.
        out.append(np.percentile(part, [5, 95], axis=0).mean(0) if name == "half-landing" else np.median(part, 0))
    return np.array(out)


def surface_fit(up, down, shift):
    """(share of the down take's points on the up take's surfaces as placed, best share after moving the
    down take back by about `shift`)."""
    from scipy.spatial import cKDTree
    if len(up) < 100 or len(down) < 100:
        return 0.0, 0.0
    tree = cKDTree(up)
    some = down[np.random.default_rng(0).permutation(len(down))[:3000]]

    def share(move):
        return float(np.isfinite(tree.query(some + move, distance_upper_bound=SAME_SURFACE)[0]).mean())
    near = np.arange(-0.3, 0.31, 0.06)
    moved = max(share(np.array([x - shift[0], y, z - shift[1]])) for x in near for z in near for y in (-0.05, 0, 0.05))
    return share(np.zeros(3)), moved


def compare(up, down, lower, upper, up_points, down_points, shared):
    """One staircase: camera centres of the two takes, the points each saw, and the number both saw (m)."""
    a, b = landmarks(up, lower, upper), landmarks(down, lower, upper)
    out = {"shared_points": int(shared)}
    if a is None or b is None:
        return {"result": "not compared", **out}
    parts = b - a
    shift = parts.mean(0)
    apart = float(np.linalg.norm(shift))
    out |= {"apart_m": round(apart, 2),
            "parts_m": {n: round(float(np.linalg.norm(p)), 2) for n, p in zip(PARTS, parts)}}
    if apart <= MAX_APART:
        return {"result": "joined", **out}
    cams = np.vstack([c[(c[:, 1] > lower + 0.1 * (upper - lower)) & (c[:, 1] < upper - 0.1 * (upper - lower))]
                      for c in (up, down)])
    from scipy.spatial import cKDTree
    near = cKDTree(cams)
    up_points, down_points = (p[near.query(p)[0] < NEAR_STAIRS] if len(p) else p for p in (up_points, down_points))
    placed, moved = surface_fit(up_points, down_points, shift)
    out |= {"surfaces_agree": round(placed, 2), "surfaces_agree_if_moved": round(moved, 2)}
    return {"result": "joined" if placed >= SURFACES_AGREE and placed > moved else "apart", **out}


def check(scene, frames_json, floor_to_floor=None):
    """One entry for each pair of opposite takes of a staircase. floor_to_floor (m) scales a map that has
    not been scaled from the survey yet."""
    import pycolmap
    meta = read_json(frames_json)
    by = {f["name"]: f for f in meta["frames"]}
    rec = pycolmap.Reconstruction(scene / "sparse")
    takes, floors, take_of, labels = {}, {}, {}, {}
    for im in rec.images.values():
        f = by.get(im.name)
        if not im.has_pose or not f or not f.get("folder"):
            continue
        if key := staircase(f["folder"]):
            take = (*key, f["clip"])
            labels[take] = f.get("take") or Path(meta["videos"][f["clip"] - 1][0]).name
            takes.setdefault(take, []).append((f["time"], *im.projection_center()))
            take_of[im.image_id] = take
        else:
            floors.setdefault(parse(f["folder"])[1], []).append(im.projection_center()[1])
    level = {k: float(np.median(v)) for k, v in floors.items()}
    path = {k: np.array(sorted(v))[:, 1:] for k, v in takes.items()}
    pairs = [(a, b) for a in sorted(path) for b in sorted(path)
             if a[:3] == b[:3] and a[3] and not b[3] and a[1] in level and a[2] in level]
    if not pairs:
        return []
    seen, shared = {k: [] for k in path}, dict.fromkeys(pairs, 0)
    for p in rec.points3D.values():
        who = {take_of[e.image_id] for e in p.track.elements if e.image_id in take_of}
        for k in who:
            seen[k].append(p.xyz)
        for pair in pairs if len(who) > 1 else ():
            shared[pair] += who.issuperset(pair)
    out = []
    for a, b in pairs:
        letter, low, high = a[:3]
        lower, upper = level[low], level[high]
        info = {"staircase": letter, "floors": [low, high],
                "videos": [labels[a], labels[b]]}
        if upper <= lower:
            out.append({**info, "result": "not compared", "shared_points": shared[a, b]})
            continue
        s = floor_to_floor / (upper - lower) if floor_to_floor else 1.0
        points = [np.array(seen[k]).reshape(-1, 3) * s for k in (a, b)]
        out.append({**info, **compare(path[a] * s, path[b] * s, lower * s, upper * s, *points, shared[a, b])})
    return out


def describe(join):
    """One plain line about a pair of takes."""
    both = " and ".join(join["videos"])
    if join["result"] == "not compared":
        return f"{both}: too few placed frames on the stairs to compare the two takes"
    if join["result"] == "apart":
        return (f"{both} are {join['apart_m']:.2f} m apart on the same staircase (at most {MAX_APART} m), so it is "
                f"built twice. If these are two different staircases, name them StairsA and StairsB")
    text = f"{both} meet on the same staircase, {join['apart_m']:.2f} m apart"
    return text if join["shared_points"] else text + ", but share no 3D points. Look at the stairs in the viewer"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scene", type=Path, required=True)
    ap.add_argument("--frames-json", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    joins = check(args.scene, args.frames_json)
    warnings = [describe(j) for j in joins
                if j["result"] == "not compared" or j["result"] == "joined" and not j["shared_points"]]
    write_json(args.out, {"max_apart_m": MAX_APART, "staircases": joins, "warnings": warnings})
    for j in joins:
        log(describe(j))
    if any(j["result"] == "apart" for j in joins):
        log("A staircase is built twice. Not training on this map.")
        sys.exit(DOUBLED)
    if not joins:
        log("No staircase was filmed in both directions; nothing to compare")


if __name__ == "__main__":
    main()
