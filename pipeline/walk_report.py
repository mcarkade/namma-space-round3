"""Check the camera path of an aligned run whose frames are sorted into floor/stairs folders.

    python pipeline/walk_report.py --run work/runs/office --out reports/office

Writes walk_topdown.png and walk_side.png (cameras coloured by folder, numbered every 20 frames)
and walk.json: per folder the frames placed and the camera height (median, spread), and per
storey the floor level and the camera-height spread. Heights are in the aligned frame (metres,
+Y up, the first frame's floor at 0).
"""
import argparse
from pathlib import Path

import cv2
import numpy as np
import pycolmap

from common import log, read_json, write_json

COLOURS = [(230, 120, 30), (40, 160, 40), (40, 40, 220), (180, 60, 180), (30, 170, 200), (120, 120, 120)]


def draw(points, labels, order, names, axes, path, title):
    """points (N, 3); axes: two coordinate indices to plot; one colour per folder, in walk order."""
    p = points[:, axes] * [1, -1]   # screen y grows downwards
    lo, hi = p.min(0) - 1, p.max(0) + 1
    scale = min(1500 / (hi[0] - lo[0]), 900 / (hi[1] - lo[1]))
    folders = list(dict.fromkeys(labels[o] for o in order))
    size = ((hi - lo) * scale).astype(int) + [40, 80]
    pad = max(0, 160 * len(folders) + 40 - size[0]) // 2   # wide enough for the title and legend
    size[0] += 2 * pad
    img = np.full((size[1], size[0], 3), 255, np.uint8)
    xy = ((p - lo) * scale).astype(int) + [20 + pad, 60]
    for i in range(1, len(xy)):
        if labels[order[i]] == labels[order[i - 1]]:
            cv2.line(img, tuple(xy[order[i - 1]]), tuple(xy[order[i]]), (210, 210, 210), 1, cv2.LINE_AA)
    for j, (pt, lab) in enumerate(zip(xy, labels)):
        cv2.circle(img, tuple(pt), 3, COLOURS[folders.index(lab) % len(COLOURS)], -1, cv2.LINE_AA)
    for rank, j in enumerate(order):
        if rank % 20 == 0:
            cv2.putText(img, names[j], tuple(xy[j] + [4, -4]), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (0, 0, 0), 1, cv2.LINE_AA)
    cv2.putText(img, title, (20, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 1, cv2.LINE_AA)
    for k, lab in enumerate(folders):
        cv2.circle(img, (30 + 160 * k, 45), 5, COLOURS[k % len(COLOURS)], -1)
        cv2.putText(img, lab, (40 + 160 * k, 50), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1, cv2.LINE_AA)
    cv2.putText(img, f"1 m = {scale:.0f} px", (size[0] - 140, 75 if pad else 25), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1)
    cv2.imwrite(str(path), img, [cv2.IMWRITE_PNG_COMPRESSION, 9])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    frames = read_json(args.run / "frames.json")["frames"]
    folder_of = {f["name"]: f.get("folder") or "all" for f in frames}
    source = {f["name"]: Path(f["source"]).stem for f in frames}
    scene = args.run / "sfm" / "scene"
    align = read_json(scene / "alignment.json")
    rec = pycolmap.Reconstruction(scene / "sparse")
    ims = sorted(rec.images.values(), key=lambda im: im.name)
    c = np.array([im.projection_center() for im in ims])
    labels = [folder_of[im.name] for im in ims]
    names = [source[im.name] for im in ims]
    order = list(range(len(ims)))   # names p_NNNNN sort in capture order
    draw(c, labels, order, names, (0, 2), args.out / "walk_topdown.png", "Cameras from above (x right, z down)")
    draw(c, labels, order, names, (0, 1), args.out / "walk_side.png", "Cameras from the side (x right, height up)")
    folders = {}
    for lab in dict.fromkeys(folder_of.values()):
        ys = c[[i for i, l in enumerate(labels) if l == lab], 1]
        folders[lab] = {"frames": sum(1 for v in folder_of.values() if v == lab), "placed": int(len(ys)),
                        "camera_y_median_m": round(float(np.median(ys)), 3) if len(ys) else None,
                        "camera_y_std_m": round(float(np.std(ys)), 3) if len(ys) else None,
                        "camera_y_p10_p90_m": [round(float(v), 3) for v in np.percentile(ys, [10, 90])] if len(ys) else None}
    report = {"alignment_floors": align["floors"], "scale_to_metres": align["scale_to_metres"],
              "camera_height_m": align["camera_height_m"], "folders": folders,
              "extent_m": np.round(c.max(0) - c.min(0), 2).tolist()}
    floors = sorted(k for k in folders if k.startswith("floor"))
    if len(floors) >= 2:
        report["floor_to_floor_m"] = round(folders[floors[1]]["camera_y_median_m"] - folders[floors[0]]["camera_y_median_m"], 3)
    write_json(args.out / "walk.json", report)
    for lab, f in folders.items():
        log(f"{lab}: placed {f['placed']}/{f['frames']}, camera height median {f['camera_y_median_m']} m, 10-90% {f['camera_y_p10_p90_m']}")
    if "floor_to_floor_m" in report:
        log(f"Floor to floor (camera medians): {report['floor_to_floor_m']} m")


if __name__ == "__main__":
    main()
