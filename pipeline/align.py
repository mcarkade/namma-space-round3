"""Stage 3: put the reconstruction in a walkable frame: metres, +Y up, floor at y = 0.

  * Up: the phone is held level in landscape, so every frame's sideways axis is
    horizontal however far the phone tilts up or down. World up is the direction
    at right angles to all of them. That estimate is then refined with a plane
    fitted to the floor.
  * Floors: under each camera, the floor is the lowest dense surface. The floor
    heights of all cameras cluster into one level per storey; cameras between
    levels are on the stairs.
  * Scale: the SOP has the phone held at chest height, so the median camera
    height above the floor is set to --camera-height (1.30 m by default). Within
    the usual spread of people's heights this is right to about 10%, which is
    enough for walking speed, eye height and step limits.
  * Yaw: walls are turned to line up with the X and Z axes, so the minimap reads
    naturally.
  * Origin: the floor point under the first frame, the start of the walk.
  * Raked or stepped floors: with --measurements naming the level stretches of the walk (see stepped.py),
    up comes from the sideways axes and those stretches, and the scale, the floor level and the camera
    plane come from the frames in them instead of from every camera on the floor.

The model in <scene>/sparse is rewritten in place; alignment.json records the
transform and the floors.
"""
import argparse
from pathlib import Path

import cv2
import numpy as np
import pycolmap

import stepped
from common import log, no_geometry, read_json, write_json


def unit(v):
    return v / np.linalg.norm(v)


def rotation_to_y(u):
    """Rotation matrix taking unit vector u to +Y."""
    y = np.array([0.0, 1.0, 0.0])
    v, c = np.cross(u, y), float(np.dot(u, y))
    if np.linalg.norm(v) < 1e-9:
        return np.eye(3) if c > 0 else np.diag([1.0, -1.0, -1.0])
    k = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + k + k @ k / (1 + c)


def camera_up(rots):
    """World up from camera orientations. Sideways axes are horizontal, so up is their common
    normal. Falls back to the mean image-up direction when the walk hardly turns."""
    mean_up = unit(-rots[:, 1, :].mean(0))
    _, s, vt = np.linalg.svd(rots[:, 0, :], full_matrices=False)
    if s[1] < 0.1 * s[0]:
        log("The walk hardly turns; taking up from the mean camera direction")
        return mean_up
    n = vt[2]
    return n if n @ mean_up > 0 else -n


def local_floors(cams, pts, radius, below, seen=None):
    """Height of the lowest dense surface under each camera (heights are along +Y). A walking
    camera looks ahead, so where the floor at its feet was never seen the search widens, up to
    three times the radius, rather than reaching further everywhere and into other storeys.
    seen: optional per-camera boolean mask of the points it may use (in a building, the points its
    own part of the walk saw, so a camera upstairs does not measure down to the floor below)."""
    floors = np.full(len(cams), np.nan)
    for i, c in enumerate(cams):
        d2 = (pts[:, 0] - c[0]) ** 2 + (pts[:, 2] - c[2]) ** 2
        mine = True if seen is None else seen[i]
        for r in (radius, 2 * radius, 3 * radius):
            h = pts[(d2 < r ** 2) & (pts[:, 1] < c[1] - below) & mine, 1]
            if len(h) >= 20:
                floors[i] = np.percentile(h, 5)
                break
    return floors


def cluster_levels(values, gap, min_count):
    """Group sorted 1-D values split at gaps larger than gap; keep groups with enough members."""
    order = np.argsort(values)
    groups, cur = [], [order[0]]
    for a, b in zip(order[:-1], order[1:]):
        if values[b] - values[a] > gap:
            groups.append(cur)
            cur = []
        cur.append(b)
    groups.append(cur)
    return [g for g in groups if len(g) >= min_count]


def manhattan_yaw(pts, cell):
    """Angle (radians) of the dominant wall direction in plan view, folded into [-45°, 45°)."""
    xz = pts[:, [0, 2]]
    lo = xz.min(0)
    ij = ((xz - lo) / cell).astype(int)
    size = ij.max(0) + 1
    if size.max() > 4000:
        return 0.0
    img = np.zeros((size[1], size[0]), np.float32)
    np.add.at(img, (ij[:, 1], ij[:, 0]), 1.0)
    img = cv2.GaussianBlur(np.minimum(img, 5.0), (0, 0), 1.5)
    gx, gy = cv2.Sobel(img, cv2.CV_32F, 1, 0), cv2.Sobel(img, cv2.CV_32F, 0, 1)
    mag = np.hypot(gx, gy).ravel()
    ang = np.mod(np.arctan2(gy, gx).ravel(), np.pi / 2)
    hist, edges = np.histogram(ang, bins=90, range=(0, np.pi / 2), weights=mag)
    hist = np.convolve(np.r_[hist[-2:], hist, hist[:2]], np.ones(5) / 5, "valid")
    best = (edges[np.argmax(hist)] + edges[1] / 2)
    return float(best if best < np.pi / 4 else best - np.pi / 2)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scene", type=Path, required=True, help="undistorted scene folder with sparse/")
    ap.add_argument("--camera-height", type=float, default=1.30, help="camera height above the floor in metres")
    ap.add_argument("--frames-json", type=Path, help="frames.json with floor/stairs folders (sets up from the floors)")
    ap.add_argument("--levels-from-cameras", action="store_true",
                    help="with floor folders: each storey's level is its camera plane minus the first storey's "
                         "camera height, instead of the floor found under its cameras. For shiny floors, whose "
                         "reflections read as floor below the real one")
    ap.add_argument("--measurements", type=Path,
                    help="survey JSON; only its stepped_floor entry is read here (level stretches of a raked floor)")
    args = ap.parse_args()

    rec = pycolmap.Reconstruction(args.scene / "sparse")
    images = sorted(rec.images.values(), key=lambda im: im.name)
    centers = np.array([im.projection_center() for im in images])
    rots = np.array([im.cam_from_world().rotation.matrix() for im in images])
    pts = np.array([p.xyz for p in rec.points3D.values()])

    # 0. Level stretches of a raked floor, if the survey names them.
    ranges, stepped_info = None, None
    if args.measurements:
        try:   # a survey mistake leaves the default alignment, said in the report, rather than stopping the build
            ranges = stepped.level_ranges(read_json(args.measurements))
            if ranges and not args.frames_json:
                raise ValueError("stepped_floor needs --frames-json to find its frames.")
            names = stepped.reference_frames(ranges, read_json(args.frames_json)) if ranges else []
        except ValueError as e:
            ranges, stepped_info = None, {"used": False, "reason": str(e)}
            log(f"! stepped_floor not used: {e}")
    if ranges:
        row_of = {im.name: i for i, im in enumerate(images)}
        groups = [[row_of[n] for n in g if n in row_of] for g in names]
        level = np.zeros(len(images), bool)
        level[[i for g in groups for i in g]] = True
        if level.sum() < stepped.MIN_FRAMES:
            stepped_info = {"used": False, "reason": f"only {int(level.sum())} placed frames in the level stretches"}
            log(f"! stepped_floor not used: {stepped_info['reason']}")
            ranges = None

    # 1. Up from the cameras.
    up = stepped.up(rots, [centers[g] for g in groups]) if ranges else camera_up(rots)
    R = rotation_to_y(up)
    c, p = centers @ R.T, pts @ R.T

    # 1b. Floor folders: the phone is held at the same height all along one floor,
    #     so up is the normal shared by each floor's camera plane (one offset per floor). A floor-plane
    #     fit would mix storeys that a slight tilt has run together, so it is skipped then.
    by_floor, seen = {}, None
    if args.frames_json:
        folder = {f["name"]: f.get("folder") for f in read_json(args.frames_json)["frames"]}
        for i, im in enumerate(images):
            if (folder.get(im.name) or "").startswith("floor"):
                by_floor.setdefault(folder[im.name], []).append(i)
        if any(folder.get(im.name) for im in images):
            # Points each part of the walk saw: storeys stacked in plan must not measure each other.
            group = [folder.get(im.name) for im in images]
            row = {im.image_id: i for i, im in enumerate(images)}
            masks = {g: np.zeros(len(pts), bool) for g in set(group)}
            for j, pt in enumerate(rec.points3D.values()):
                for el in pt.track.elements:
                    masks[group[row[el.image_id]]][j] = True
            seen = [masks[g] for g in group]
    by_floor = {k: v for k, v in by_floor.items() if len(v) >= 10}
    if by_floor and not ranges:   # a raked floor's cameras are not one plane
        stacked = np.concatenate([c[v] - c[v].mean(0) for v in by_floor.values()])
        n = np.linalg.svd(stacked, full_matrices=False)[2][2]
        n = n if n[1] > 0 else -n
        tilt = np.degrees(np.arccos(np.clip(n[1], -1, 1)))
        R = rotation_to_y(n) @ R
        c, p = centers @ R.T, pts @ R.T
        log(f"Up from the camera planes of {len(by_floor)} floor folder(s): {tilt:.1f} degrees from the camera estimate")

    # 2. Floors under the cameras, measured in model units first.
    if by_floor:   # per floor: its cameras over the points it saw
        rough = float(np.median([np.median(c[v, 1]) - np.percentile(
            p[seen[v[0]] & (p[:, 1] < np.median(c[v, 1])), 1], 5) for v in by_floor.values()]))
    else:
        rough = np.median(c[:, 1]) - np.percentile(p[p[:, 1] < np.median(c[:, 1]), 1], 5)
    floors = local_floors(c, p, 0.6 * rough, 0.3 * rough, seen)
    ok = ~np.isnan(floors)
    if ok.sum() < max(5, 0.2 * len(c)):
        no_geometry("Could not find the floor under enough cameras. Keep more floor in view on the return walk.")
    basis = ok
    if ranges:
        basis = ok & level
        if basis.sum() < 5:
            log("! The floor was not found under the level stretches; scaling from all cameras")
            basis = ok
    heights = c[basis, 1] - floors[basis]
    unit_h = np.median(heights)

    # 3. Refine up with a plane through floor points under the cameras of the main level.
    levels = cluster_levels(floors[ok], 0.5 * unit_h, max(5, int(0.05 * ok.sum())))
    main = max(levels, key=len)
    idx = np.flatnonzero(ok)[main]
    sel = np.zeros(len(p), bool)
    for i in idx:
        d2 = (p[:, 0] - c[i, 0]) ** 2 + (p[:, 2] - c[i, 2]) ** 2
        sel |= (d2 < (0.6 * unit_h) ** 2) & (np.abs(p[:, 1] - floors[i]) < 0.05 * unit_h)
    fp = p[sel]
    if len(fp) >= 50 and not by_floor and not ranges:
        n = np.linalg.svd(fp - fp.mean(0), full_matrices=False)[2][2]
        n = n if n[1] > 0 else -n
        tilt = np.degrees(np.arccos(np.clip(n[1], -1, 1)))
        if tilt < 10:
            R = rotation_to_y(n) @ R
            c, p = centers @ R.T, pts @ R.T
            floors = local_floors(c, p, 0.6 * unit_h, 0.3 * unit_h, seen)
            ok = ~np.isnan(floors)
            heights = c[ok, 1] - floors[ok]
            log(f"Floor plane refined the up direction by {tilt:.1f} degrees")
        else:
            log(f"Floor plane disagrees with the cameras by {tilt:.0f} degrees; keeping the camera estimate")

    # 3b. Raked floor: refine up with the floor under the level stretches, if that is a wide patch that agrees.
    if ranges:
        n = stepped.floor_normal(p, c[basis], floors[basis], unit_h)
        tilt = None if n is None else stepped.tilt_deg(n)
        refined = tilt is not None and tilt < stepped.FLOOR_TILT_DEG
        if refined:
            R = rotation_to_y(n) @ R
            c, p = centers @ R.T, pts @ R.T
            floors = local_floors(c, p, 0.6 * unit_h, 0.3 * unit_h, seen)
            ok = ~np.isnan(floors)
            basis = ok & level if (ok & level).sum() >= 5 else ok
            heights = c[basis, 1] - floors[basis]
            log(f"Floor under the level stretches refined the up direction by {tilt:.2f} degrees")

    # 4. Scale from the camera height above the floor.
    scale = args.camera_height / float(np.median(heights))

    # 5. Yaw from the walls (points between knee and head height above their floor).
    wall = (p[:, 1] > np.nanmin(floors) + 0.3 * unit_h) & (p[:, 1] < np.nanmax(floors) + 1.3 * unit_h)
    yaw = manhattan_yaw(p[wall], 0.02 * unit_h)
    Ry = np.array([[np.cos(yaw), 0, np.sin(yaw)], [0, 1, 0], [-np.sin(yaw), 0, np.cos(yaw)]])
    R = Ry @ R

    # 6. Origin under the first frame, on the storey level nearest its own floor estimate (one
    #    camera's estimate can catch a desk top or a reflection in a shiny floor).
    #    With floor folders, each storey's level is the median floor under that folder's cameras:
    #    reflections and stair cameras fill the gaps between storeys, so clustering would merge them.
    rows = by_floor
    if ranges:   # a floor with level stretches takes its level and camera plane from them
        rows = {k: [i for i in v if level[i]] if level[v].sum() >= 5 else v for k, v in by_floor.items()}
        rows = rows or {None: np.flatnonzero(level)}
    folder_level = {k: float(np.nanmedian(floors[v])) for k, v in rows.items()}
    if folder_level and args.levels_from_cameras:
        plane = {k: float(np.median(c[v, 1])) for k, v in rows.items()}
        base = min(plane, key=plane.get)
        h_cam = plane[base] - folder_level[base]
        folder_level = {k: plane[k] - h_cam for k in plane}
    if folder_level:
        level_h = np.array(list(folder_level.values()))
        ref = floors[0] if ok[0] else level_h.min()
    else:
        groups = cluster_levels(floors[ok], 0.5 * unit_h, max(5, int(0.05 * ok.sum()))) or [np.arange(ok.sum())]
        level_h = np.array([np.median(floors[ok][g]) for g in groups])
        ref = floors[0] if ok[0] else np.median(floors[ok][max(groups, key=len)])
    first_floor = float(level_h[np.argmin(np.abs(level_h - ref))])
    start = R @ centers[0]
    origin = np.array([start[0], first_floor, start[2]])
    t = -scale * origin
    sim = pycolmap.Sim3d(scale, pycolmap.Rotation3d(R), t)
    rec.transform(sim)
    rec.write(args.scene / "sparse")

    # Report floors and the start pose in the new frame.
    c = np.array([im.projection_center() for im in sorted(rec.images.values(), key=lambda im: im.name)])
    floors_m = scale * (floors - first_floor)
    if folder_level:
        floor_list = sorted(({"y": round(scale * (y - first_floor), 3), "cameras": len(by_floor.get(k, c)),
                              **({"folder": k} if k else {})}
                             for k, y in folder_level.items()), key=lambda f: f["y"])
    else:
        levels = cluster_levels(floors_m[ok], 0.6 * args.camera_height, max(5, int(0.05 * ok.sum())))
        levels = sorted(levels, key=lambda g: np.median(floors_m[ok][g]))
        floor_list = [{"y": round(float(np.median(floors_m[ok][g])), 3), "cameras": len(g)} for g in levels]
    fwd = sorted(rec.images.values(), key=lambda im: im.name)[0].cam_from_world().rotation.matrix()[2]
    spawn_yaw = float(np.arctan2(-fwd[0], -fwd[2]))
    report = {
        "scale_to_metres": scale, "camera_height_m": args.camera_height,
        "rotation": R.tolist(), "translation": t.tolist(), "yaw_correction_deg": round(np.degrees(yaw), 2),
        "floors": floor_list,
        "spawn": {"position": [round(float(c[0, 0]), 3), 0.0, round(float(c[0, 2]), 3)], "yaw": round(spawn_yaw, 4)},
        "camera_height_spread_m": round(float(np.std(scale * heights)), 3),
        "bounds": {"min": np.percentile(np.array([pp.xyz for pp in rec.points3D.values()]), 1, axis=0).round(3).tolist(),
                   "max": np.percentile(np.array([pp.xyz for pp in rec.points3D.values()]), 99, axis=0).round(3).tolist()},
    }
    if ranges:
        stepped_info = stepped.report(ranges, groups, c[:, 1], rots[:, 0, :] @ R[1], tilt, refined)
        for w in stepped_info["warnings"]:
            log(f"! {w}")
    if stepped_info:
        report["stepped_floor"] = stepped_info
    write_json(args.scene / "alignment.json", report)
    log(f"Aligned: scale {scale:.4f}, yaw correction {report['yaw_correction_deg']} deg, "
        f"{len(floor_list)} floor(s) at {[f['y'] for f in floor_list]} m")


if __name__ == "__main__":
    main()
