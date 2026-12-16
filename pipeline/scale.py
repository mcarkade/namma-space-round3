"""Put a scene in metres from the taped height between floors, or from the taped camera height.

align.py levels the model and gives it a first scale. On shiny floors its camera-height scale is
unreliable: the floor found under a camera can be the mirror image of the floor, so the camera looks
too high and the model too small. The taped height between floors does not have that problem:

  1. Each floor's camera plane is the median height of the cameras in its floor videos. The phone is
     held the same way on every floor, so the gap between two planes is the height between those floors.
  2. One uniform scale makes the gaps match the taped floor-to-floor heights (stairs risers x steps).
     A uniform scale keeps the stairs in proportion; nothing is stretched.
  3. Each floor surface is the densest band of points 0.9-1.9 m under that floor's cameras. The model is
     shifted so the lowest floor is at y = 0, and the camera height is the plane-to-surface distance.
  4. The camera heights of all floors must agree within 10%. If they do not, the floors were mapped at
     different sizes; the scene is left unchanged and the script exits with code 3. With --keep-anyway
     the scene is scaled for possible recovery, and scale.json records the spread.

A single floor has no stairs, so there is no floor-to-floor height. Its scale comes from the taped camera
height (camera_height_cm, floor to lens with the phone held as when filming): one uniform scale makes the
camera plane that height above the floor surface. Without a taped camera height the script stops; it
never assumes one.

A raked or stepped floor (an auditorium) has no single camera plane, and the floor under its median camera
is a seating tier. When the measurements name its level stretches (stepped_floor, see stepped.py), that
floor's camera plane and floor surface come from the frames in those stretches, where camera_height_cm
was taped. Other floors, and every floor without the entry, are measured as before.

The measurements file also names the floors (floor_names, keyed by the floor codes in the video names).
Rewrites <scene>/sparse in place, updates alignment.json and writes scale.json.

    python pipeline/scale.py --scene work/runs/office/sfm/scene --frames-json work/runs/office/frames.json \
        --measurements capture/measurements.json
"""
import argparse
import sys
from pathlib import Path

import numpy as np
import pycolmap
from scipy.spatial import cKDTree

import stepped
from common import log, no_geometry, read_json, write_json
from folders import floor_number, parse
from survey import taped_spacing

UNDER = (0.9, 1.9)   # m under the lens where the floor of a hand-held phone can be
BIN = 0.02
MAX_HEIGHT_SPREAD = 0.10   # camera heights of the floors may differ by this fraction
FLOORS_DISAGREE = 3        # exit code: run.py maps again from the same matches


def floor_surface(points, cams):
    """Height of the densest band of points under the cameras."""
    cy = float(np.median(cams[:, 1]))
    d, _ = cKDTree(cams[:, [0, 2]]).query(points[:, [0, 2]])
    m = (d < 0.6) & (points[:, 1] > cy - UNDER[1]) & (points[:, 1] < cy - UNDER[0])
    if m.sum() < 50:
        no_geometry("Too few points under the floor cameras to find the floor surface.")
    h, e = np.histogram(points[m, 1], bins=np.arange(cy - UNDER[1], cy - UNDER[0] + BIN, BIN))
    peak = e[int(np.argmax(h))] + BIN / 2
    return float(np.median(points[m & (np.abs(points[:, 1] - peak) < 0.05), 1]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scene", type=Path, required=True, help="aligned scene folder (sparse/ and alignment.json)")
    ap.add_argument("--frames-json", type=Path, required=True)
    ap.add_argument("--measurements", type=Path, required=True)
    ap.add_argument("--keep-anyway", action="store_true", help="scale the scene even when the floors disagree")
    args = ap.parse_args()

    meas = read_json(args.measurements)
    floor_names = meas.get("floor_names") or {}
    names = {floor_number(k): v for k, v in floor_names.items()}
    codes = {floor_number(k): k.strip().upper() for k in floor_names}
    spacing = taped_spacing(meas)
    align = read_json(args.scene / "alignment.json")
    rec = pycolmap.Reconstruction(args.scene / "sparse")
    frames_meta = read_json(args.frames_json)
    folder = {f["name"]: f.get("folder") for f in frames_meta["frames"]}
    stepped_info = None
    try:   # a survey mistake leaves the default measurement, said in scale.json, rather than stopping the build
        ranges = stepped.level_ranges(meas)
        on_level = {n for g in stepped.reference_frames(ranges, frames_meta) for n in g} if ranges else set()
    except ValueError as e:
        ranges, on_level, stepped_info = None, set(), {"used": False, "reason": str(e)}
        log(f"! stepped_floor not used: {e}")
    floor_of = {n: parse(f)[1] for n, f in folder.items() if f and parse(f)[0] == "floor"}
    # Only the floors in this model: a storey that did not join through the stairs is in another piece.
    floors = sorted({floor_of[im.name] for im in rec.images.values() if im.has_pose and im.name in floor_of})
    if not floors:
        no_geometry("Only staircase frames were placed. There is no floor to scale.")
    missing = [f"floor{n}" for n in floors if n not in names]
    if missing:
        raise SystemExit(f"floor_names in {args.measurements} has no name for {', '.join(missing)}")

    def cams(k):
        return np.array([im.projection_center() for im in rec.images.values()
                         if im.has_pose and floor_of.get(im.name) == k])

    def level_cams(k):
        return np.array([im.projection_center() for im in rec.images.values()
                         if im.has_pose and floor_of.get(im.name) == k and im.name in on_level]).reshape(-1, 3)

    stepped_floors = [f for f in floors if len(level_cams(f)) >= stepped.MIN_FRAMES]

    def basis(k):
        """The cameras that measure floor k: its level stretches when it has them."""
        return level_cams(k) if k in stepped_floors else cams(k)

    if ranges:
        stepped_info = {"used": bool(stepped_floors), "measured_from_level_stretches": [names[f] for f in stepped_floors],
                        "reference_frames": {names[f]: len(level_cams(f)) for f in stepped_floors}}
        log("Level stretches measure " + (", ".join(names[f] for f in stepped_floors) or "no floor: too few placed frames"))

    plane = {f: float(np.median(basis(f)[:, 1])) for f in floors}
    pairs = [(a, b) for a, b in zip(floors, floors[1:]) if (a, b) in spacing]
    if len(floors) > 1 and not pairs:
        raise SystemExit(f"No taped floor-to-floor height between adjacent floors; add a stairs entry.")
    taped_cam = meas.get("camera_height_cm")
    if taped_cam is not None and not (np.isfinite(taped_cam) and taped_cam > 0):
        raise SystemExit(f"camera_height_cm in {args.measurements} must be a positive number")
    if pairs:
        if any(plane[b] <= plane[a] for a, b in pairs):
            no_geometry("The reconstructed floors are out of order. Check the floor labels and stairs.")
        k = sum(spacing[p] for p in pairs) / sum(plane[b] - plane[a] for a, b in pairs)
    elif taped_cam:
        # One floor: scale so the camera plane is the taped camera height above the floor surface.
        pts = np.array([p.xyz for p in rec.points3D.values()])
        height = plane[floors[0]] - floor_surface(pts, basis(floors[0]))
        if height <= 0:
            no_geometry("The camera path is below the reconstructed floor.")
        k = taped_cam / 100 / height
    else:
        if len(names) > 1 and spacing:
            no_geometry("The floors did not join and no camera height was available to scale a single floor.")
        raise SystemExit("One floor and no stairs: there is no floor-to-floor height, so the scale must come "
                         f"from the taped camera height. Add camera_height_cm to {args.measurements}.")
    rec.transform(pycolmap.Sim3d(k, pycolmap.Rotation3d(np.eye(3)), np.zeros(3)))

    points = np.array([p.xyz for p in rec.points3D.values()])
    surface = {f: floor_surface(points, basis(f)) for f in floors}
    base = surface[floors[0]]
    rec.transform(pycolmap.Sim3d(1.0, pycolmap.Rotation3d(np.eye(3)), np.array([0.0, -base, 0.0])))

    if not pairs:
        # The floor band is found again at the new scale and can move by a bin; one more uniform scale about
        # the floor (now y = 0) puts the camera plane exactly the taped height above it.
        height = float(np.median(basis(floors[0])[:, 1]))
        if height <= 0:
            no_geometry("The camera path is below the reconstructed floor.")
        k2 = taped_cam / 100 / height
        rec.transform(pycolmap.Sim3d(k2, pycolmap.Rotation3d(np.eye(3)), np.zeros(3)))
        k, base = k * k2, base * k2
        surface = {f: base for f in floors}   # level 0
    plane = {f: float(np.median(basis(f)[:, 1])) for f in floors}
    level = {f: surface[f] - base for f in floors}
    cam_h = {f: plane[f] - level[f] for f in floors}
    if min(cam_h.values()) <= 0:
        no_geometry("At least one reconstructed floor lies above the camera path.")
    spread = max(cam_h.values()) / min(cam_h.values())
    if spread > 1 + MAX_HEIGHT_SPREAD:
        # The phone is held the same way on every floor. Camera heights that disagree mean the mapper
        # joined floors reconstructed at different sizes (or bent one), so the model is not usable.
        log("Camera height per floor: " + ", ".join(f"{names[f]} {h:.3f} m" for f, h in cam_h.items())
            + f". They differ by {100 * (spread - 1):.0f}%: the floors were reconstructed at different sizes.")
        if not args.keep_anyway:
            sys.exit(FLOORS_DISAGREE)
    rec.write(args.scene / "sparse")
    checks = [{"what": f"{names[a]} to {names[b]}, floor surfaces", "taped_m": round(spacing[(a, b)], 3),
               "model_m": round(level[b] - level[a], 3)} for a, b in pairs]
    if taped_cam and pairs:
        checks.append({"what": "camera height (not a scale input)", "taped_m": taped_cam / 100,
                       "model_m": round(float(np.mean(list(cam_h.values()))), 3)})
    for c in checks:
        c["error_pct"] = round(100 * (c["model_m"] / c["taped_m"] - 1), 1)
        log(f"{c['what']}: {c['model_m']:.3f} m in the model, {c['taped_m']:.3f} m measured ({c['error_pct']:+.1f}%)")

    c = np.array([im.projection_center() for im in rec.images.values() if im.has_pose])
    align["scale_to_metres"] *= k
    if "translation" in align:
        align["translation"] = (k * np.asarray(align["translation"]) - [0.0, base, 0.0]).tolist()
    align["camera_height_m"] = round(float(np.mean(list(cam_h.values()))), 3)
    align["floors"] = [{"y": round(level[f], 3), "cameras": int(len(cams(f))), "folder": f"floor{f}",
                        "name": names[f], "code": codes[f]}
                       for f in floors]
    spawn = k * np.array(align["spawn"]["position"], dtype=float) - [0.0, base, 0.0]
    spawn[1] = 0.0
    align["spawn"]["position"] = [round(float(x), 3) for x in spawn]
    align["bounds"] = {"min": [round(float(x), 3) for x in c.min(0) - 1.5],
                       "max": [round(float(x), 3) for x in c.max(0) + 1.5]}
    write_json(args.scene / "alignment.json", align)
    write_json(args.scene / "scale.json", {
        "scale_factor": k,
        "camera_height_m": {names[f]: round(h, 3) for f, h in cam_h.items()},
        "floor_levels_m": {names[f]: round(level[f], 3) for f in floors},
        "floors_disagree_pct": round(100 * (spread - 1), 1) if spread > 1 + MAX_HEIGHT_SPREAD else None,
        "checks": checks, **({"stepped_floor": stepped_info} if stepped_info else {})})
    log(f"Scaled x{k:.4f}; floors at {[round(level[f], 3) for f in floors]} m; camera height "
        + ", ".join(f"{h:.3f}" for h in cam_h.values()) + " m")


if __name__ == "__main__":
    main()
