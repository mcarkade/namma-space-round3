"""Train a multi-storey building one storey at a time in its shared, aligned frame, then merge.

Frames in floor and stairs folders (see folders.py) are solved as one model by sfm.py
and put in metres by align.py. Training the whole building at once spends the Gaussian budget on
both floors and lets look-alike floors pull at each other, so instead:

    python pipeline/storeys.py split --run work/runs/office     # one scene per storey
    python pipeline/train.py --scene work/runs/office/storey1/scene --out work/runs/office/storey1/train ...
    python pipeline/train.py --scene work/runs/office/storey2/scene --out work/runs/office/storey2/train ...
    python pipeline/storeys.py merge --run work/runs/office     # -> work/runs/office/train/point_cloud.ply
    python pipeline/storeys.py eval --run work/runs/office      # merged model on each storey's held-out views

Storey N trains on floorN/ plus every stairs folder that touches floor N. Its SfM points are the ones
seen by at least two of its frames. The merge keeps each storey between two cuts: just under the
floor above (12 cm below it), and inside a stairwell at the half-landing, so each flight comes from
the storey that filmed it. A stairwell is the area within 1.2 m of the stair cameras. No
transform is applied: every storey is already in the same frame. Then run.py does nav and export.
"""
import argparse
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pycolmap
from ply import read_vertices, write_vertices
from scipy.spatial import ConvexHull, QhullError

from common import log, read_json, write_json
from folders import parse

CUT_BELOW_FLOOR = 0.12   # m under the next floor's surface, so its slab underside stays with the storey below
STAIRWELL_MARGIN = 1.2   # m around the stair cameras' footprint


def walk(run):
    """{storey: [frame names on floorN/]}, {stairs folder: (floor a, floor b, [frame names])}."""
    frames = read_json(run / "frames.json")["frames"]
    folder_of = {f["name"]: f.get("folder") for f in frames}
    if not any(folder_of.values()):
        raise SystemExit("This run's frames are not sorted into floor and stairs folders.")
    storeys, stairs = {}, {}
    for name, folder in sorted(folder_of.items()):
        kind = parse(folder)
        if kind[0] == "floor":
            storeys.setdefault(kind[1], []).append(name)
        else:
            stairs.setdefault(folder, (kind[1], kind[2], []))[2].append(name)
    # scale.py lists only the floors in the main reconstruction. Other pieces have no training images.
    aligned = read_json(run / "sfm" / "scene" / "alignment.json")["floors"]
    placed = {parse(f["folder"])[1] for f in aligned if f.get("folder")}
    return {k: v for k, v in storeys.items() if not placed or k in placed}, stairs


def members(storeys, stairs, k):
    return sorted(storeys[k] + [n for a, b, names in stairs.values() if k in (a, b) for n in names])


def split(run):
    scene = run / "sfm" / "scene"
    storeys, stairs = walk(run)
    for k in sorted(storeys):
        names = set(members(storeys, stairs, k))
        out = run / f"storey{k}" / "scene"
        (out / "images").mkdir(parents=True, exist_ok=True)
        rec = pycolmap.Reconstruction(scene / "sparse")
        ids = {im.image_id for im in rec.images.values() if im.name in names}
        linked = 0
        for im in rec.images.values():
            src = scene / "images" / im.name
            dst = out / "images" / im.name
            if im.image_id in ids and src.exists() and not dst.exists():
                os.symlink(src.resolve(), dst)
            mask = scene / "masks" / f"{im.name}.png"   # person masks (people.py), if any
            if im.image_id in ids and mask.exists():
                (out / "masks").mkdir(exist_ok=True)
                if not (out / "masks" / mask.name).exists():
                    os.symlink(mask.resolve(), out / "masks" / mask.name)
            linked += dst.exists()
        drop = [pid for pid, p in rec.points3D.items()
                if sum(el.image_id in ids for el in p.track.elements) < 2]
        for pid in drop:
            rec.delete_point3D(pid)
        (out / "sparse").mkdir(exist_ok=True)
        rec.write(out / "sparse")
        (out / "alignment.json").write_bytes((scene / "alignment.json").read_bytes())
        log(f"storey {k}: {linked} training frames ({len(names)} in its folders), {rec.num_points3D():,} SfM points")


def levels(run, storeys, stairs):
    """Floor height of each storey and the stairwells. The height is align.py's level for the floor
    folder, the same one the manifest gets; failing that, median camera height minus the camera height."""
    rec = pycolmap.Reconstruction(run / "sfm" / "scene" / "sparse")
    centre = {im.name: im.projection_center() for im in rec.images.values()}
    align = read_json(run / "sfm" / "scene" / "alignment.json")
    by_folder = {f["folder"]: f["y"] for f in align.get("floors", []) if f.get("folder")}
    level = {k: by_folder[f"floor{k}"] if f"floor{k}" in by_folder else
             float(np.median([centre[n][1] for n in names if n in centre])) - align["camera_height_m"]
             for k, names in storeys.items()}
    wells = []
    for folder, (a, b, names) in stairs.items():
        xz = np.array([centre[n][[0, 2]] for n in names if n in centre])
        if len(xz) >= 3 and a in level and b in level:
            try:
                wells.append((min(a, b), ConvexHull(xz).equations, folder))
            except QhullError:
                log(f"{folder}: stair cameras lie on a line. Using the floor cut.")
    return level, wells


def inside(eqs, x, z, margin):
    return (eqs[:, 0][None] * x[:, None] + eqs[:, 1][None] * z[:, None] + eqs[:, 2][None]).max(1) <= margin


def cut(k, x, z, level, wells):
    """Height where storey k ends and storey k + 1 begins, at each (x, z); +inf above the top storey."""
    if k + 1 not in level:
        return np.full(len(x), np.inf)
    y = np.full(len(x), level[k + 1] - CUT_BELOW_FLOOR)
    for lower, eqs, _ in wells:
        if lower == k:
            y[inside(eqs, x, z, STAIRWELL_MARGIN)] = (level[k] + level[k + 1]) / 2
    return y


def merge(run):
    storeys, stairs = walk(run)
    level, wells = levels(run, storeys, stairs)
    log("storey floors at " + ", ".join(f"{k}: {v:.2f} m" for k, v in sorted(level.items()))
        + "; stairwells " + ", ".join(w[2] for w in wells))
    parts, report = [], {"levels_m": {str(k): round(v, 3) for k, v in level.items()}, "storeys": {}}
    for k in sorted(storeys):
        v = read_vertices(run / f"storey{k}" / "train" / "point_cloud.ply")
        x, y, z = (v[a].astype(np.float64) for a in "xyz")
        keep = (y < cut(k, x, z, level, wells)) & (y >= cut(k - 1, x, z, level, wells) if k - 1 in level else True)
        parts.append(v[keep])
        try:
            metrics = read_json(run / f"storey{k}" / "train" / "metrics.json")
        except (OSError, ValueError):
            metrics = {}
        report["storeys"][str(k)] = {"gaussians": int(len(v)), "kept": int(keep.sum()),
                                     "neutral": metrics.get("neutral"), "corrected": metrics.get("corrected")}
        log(f"storey {k}: keeps {keep.sum():,} of {len(v):,} Gaussians")
    out = run / "train"
    out.mkdir(exist_ok=True)
    temporary = out / "point_cloud.ply.tmp"
    write_vertices(temporary, np.concatenate(parts))
    write_json(out / "metrics.json", report)
    temporary.replace(out / "point_cloud.ply")
    log(f"Merged {sum(len(p) for p in parts):,} Gaussians into {out / 'point_cloud.ply'}")


def compare_views(alone, merged, folder_of):
    """Compare the same views, excluding frames skipped because every pixel was masked."""
    if [v["name"] for v in alone] != [v["name"] for v in merged]:
        raise ValueError("Held-out views differ between the floor and merged evaluations")
    by = {}
    for a, b in zip(alone, merged):
        if "neutral" in a and "neutral" in b:
            by.setdefault(folder_of[a["name"]], []).append((a["neutral"]["psnr"], b["neutral"]["psnr"]))
    rows = {}
    for folder, scores in sorted(by.items()):
        x, y = np.mean(scores, axis=0)
        rows[folder] = {"views": len(scores), "storey_psnr": round(float(x), 2),
                        "merged_psnr": round(float(y), 2), "clean": parse(folder)[0] == "floor"}
    return rows


def evaluation_args(alone, out):
    """Repeat the training split, including the defaults used before the split was recorded."""
    return SimpleNamespace(lpips="off", out=out, sh_interval=1000, save_comparisons=0,
                           data_factor=alone["data_factor"], holdout_gap=alone.get("holdout_gap", 0),
                           train_stride=alone.get("train_stride", 1))


def evaluate_merged(run):
    """Score the merged model on each storey's held-out views, exactly as train.py scored the storey
    alone. A drop against the storey's own score means the cut removed something those views see.
    Only the floorN/ views are a clean test: a held-out stairs frame of one storey is a training frame
    of the other, so the merged model has seen it."""
    import torch
    import train
    device = "cuda"
    v = read_vertices(run / "train" / "point_cloud.ply")
    col = lambda names: torch.from_numpy(np.stack([v[n] for n in names], 1).astype(np.float32)).to(device)
    splats = {"means": col("xyz"), "quats": col([f"rot_{i}" for i in range(4)]),
              "scales": col([f"scale_{i}" for i in range(3)]), "opacities": col(["opacity"])[:, 0],
              "sh0": col([f"f_dc_{i}" for i in range(3)])[:, None],
              "shN": col([f"f_rest_{i}" for i in range(45)]).reshape(-1, 3, 15).transpose(1, 2).contiguous()}
    storeys, _ = walk(run)
    report = read_json(run / "train" / "metrics.json")
    frames = read_json(run / "frames.json")["frames"]
    folder_of = {f["name"]: f["folder"] for f in frames}
    for k in sorted(storeys):
        if not report["storeys"][str(k)]["neutral"]:
            continue
        alone = read_json(run / f"storey{k}" / "train" / "metrics.json")
        out = run / "train" / f"eval_storey{k}"
        out.mkdir(exist_ok=True)
        args = evaluation_args(alone, out)
        scene = train.Scene(run / f"storey{k}" / "scene", args.data_factor, args.holdout_gap, args.train_stride)
        m = train.evaluate(scene, splats, args, alone["step"], device)
        rows = compare_views(alone["views"], m["views"], folder_of)
        del scene  # release these training images before loading the next floor
        report["storeys"][str(k)]["merged_neutral_psnr"] = m["neutral"]["psnr"]
        report["storeys"][str(k)]["by_folder"] = rows
        log(f"storey {k}: held-out PSNR {alone['neutral']['psnr']:.2f} alone, {m['neutral']['psnr']:.2f} in the merged model; "
            + "; ".join(f"{f} {r['storey_psnr']:.2f} -> {r['merged_psnr']:.2f} ({r['views']} views"
                        + ("" if r["clean"] else ", trained on by the other storey") + ")" for f, r in rows.items()))
    temporary = run / "train" / "metrics.json.tmp"
    write_json(temporary, report)
    temporary.replace(run / "train" / "metrics.json")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("split", "merge", "eval"))
    ap.add_argument("--run", type=Path, required=True, help="run folder with frames.json and sfm/scene (aligned)")
    args = ap.parse_args()
    {"split": split, "merge": merge, "eval": evaluate_merged}[args.action](args.run)


if __name__ == "__main__":
    main()
