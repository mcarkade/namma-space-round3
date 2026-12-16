"""Stage 6: package a trained scene for the web viewer.

Writes <viewer>/public/scenes/<id>/ with storey1.spz, storey2.spz, ... (one trained .ply per storey, in
the shared frame, see storeys.py; the viewer shows the storey the walker is on), nav.bin, manifest.json
and tour.json (the filmed path, for a hands-free walkthrough), and adds the scene to index.json. Splats
far outside the walkable area (sky seen through windows, floaters) are clipped. If a storey is over
the configured size limit (80 MB by default), its colour detail (spherical-harmonic degree) is reduced until it fits.
"""
import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pycolmap
from scipy import ndimage

from common import REPO, log, read_json, write_json

def to_spz(ply, out, max_sh, clip):
    node = shutil.which("node")
    if not node:
        raise SystemExit("Node.js is needed for the SPZ export. Install Node 20 or newer.")
    res = subprocess.run([node, str(REPO / "pipeline" / "spz.mjs"), str(ply), str(out), str(max_sh),
                          ",".join(f"{v:.3f}" for v in clip)], capture_output=True, text=True)
    if res.returncode != 0:
        raise SystemExit(f"SPZ export failed:\n{res.stderr[-2000:]}")
    return json.loads(res.stdout.strip().splitlines()[-1])


def tour(scene, step=0.1, turn=0.5):
    """The filmed camera path, smoothed and resampled every `step` metres for the viewer's ?tour=1
    playback. A radian of turning counts as `turn` metres, so the playback turns at walking pace.
    Each take is resampled on its own: nobody filmed the gap from one take's end to the next one's
    start, and a straight line across it can run through walls."""
    takes = {}
    for im in pycolmap.Reconstruction(scene / "sparse").images.values():
        takes.setdefault(int(im.name.split("_")[0][1:]), []).append(im)
    points, spans = [], []
    for clip in sorted(takes):
        ims = sorted(takes[clip], key=lambda im: im.name)
        if len(ims) > 1:
            path = take_path(ims, step, turn)
            if path:
                spans.append([len(points), len(points) + len(path) - 1])
                points += path
    # takes: first and last index of each take in points, so the walkcheck can walk each staircase on its own.
    return {"step": step, "points": points, "takes": spans}


def take_path(ims, step, turn):
    pos = np.array([im.projection_center() for im in ims])
    fwd = np.array([im.cam_from_world().rotation.matrix()[2] for im in ims])   # camera +Z in the world
    # Split before smoothing. Otherwise one missing turn becomes a long, apparently filmed walk.
    gaps = np.linalg.norm(np.diff(pos[:, [0, 2]], axis=0), axis=1) > 1.0
    edges = np.r_[0, np.flatnonzero(gaps) + 1, len(pos)]
    path = []
    for a, b in zip(edges, edges[1:]):
        if b - a > 1:
            path.extend(resample(pos[a:b], fwd[a:b], step, turn))
    return path


def resample(pos, fwd, step, turn):
    # Positions only lightly smoothed: heavier smoothing cuts the corners of doorways and turns, and the
    # walker following it in the viewer jams on the walls. The view direction is smoothed more, so turns stay calm.
    pos = ndimage.gaussian_filter1d(pos, 2, axis=0, mode="nearest")
    fwd = ndimage.gaussian_filter1d(fwd, 9, axis=0, mode="nearest")
    fwd /= np.linalg.norm(fwd, axis=1, keepdims=True)
    yaw = np.unwrap(np.arctan2(-fwd[:, 0], -fwd[:, 2]))
    pitch = np.clip(0.6 * np.arcsin(fwd[:, 1]), -0.4, 0.25)
    s = np.r_[0, np.cumsum(np.linalg.norm(np.diff(pos[:, [0, 2]], axis=0), axis=1) + turn * np.abs(np.diff(yaw)))]
    at = np.arange(0, s[-1], step)
    cols = [np.interp(at, s, v) for v in (pos[:, 0], pos[:, 1], pos[:, 2], yaw, pitch)]
    return np.round(np.stack(cols, 1), 3).tolist()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--storey-splats", type=Path, nargs="+", required=True, help="one trained point_cloud.ply per storey, lowest first")
    ap.add_argument("--scene", type=Path, required=True, help="aligned scene folder with alignment.json")
    ap.add_argument("--nav", type=Path, required=True, help="folder with nav.bin and nav.json")
    ap.add_argument("--id", required=True, help="short scene id used in the URL, for example home")
    ap.add_argument("--name", required=True, help="scene name shown in the viewer")
    ap.add_argument("--viewer", type=Path, default=REPO / "viewer")
    ap.add_argument("--margin", type=float, default=1.5, help="metres kept around the walkable area")
    ap.add_argument("--max-spz-mb", type=int, default=80, help="size limit in decimal MB per storey")
    args = ap.parse_args()
    if args.max_spz_mb < 1:
        ap.error("--max-spz-mb must be positive")

    align = read_json(args.scene / "alignment.json")
    nav = read_json(args.nav / "nav.json")
    out = args.viewer / "public" / "scenes" / args.id
    out.mkdir(parents=True, exist_ok=True)

    x0, z0 = nav["origin"]
    x1, z1 = x0 + nav["width"] * nav["cell"], z0 + nav["depth"] * nav["cell"]
    top = max(f["y"] for f in align["floors"]) if align["floors"] else 0.0
    m = args.margin
    clip = [x0 - m, -m, z0 - m, x1 + m, top + 3.5 + m, z1 + m]

    if len(args.storey_splats) != len(align["floors"]):
        raise SystemExit(f"{len(args.storey_splats)} storey models for {len(align['floors'])} floors in alignment.json")
    files = {f"storey{i}.spz": ply for i, ply in enumerate(args.storey_splats, 1)}
    for name, ply in files.items():
        for sh in (3, 2, 1, 0):
            info = to_spz(ply, out / name, sh, clip)
            log(f"{name} with SH degree {sh}: {info['bytes'] / 1e6:.1f} MB, "
                f"{info['splats']:,} splats retained, {info['clipped']} splats clipped")
            if info["bytes"] <= args.max_spz_mb * 1_000_000:
                break
        else:
            raise SystemExit(f"Even without colour detail {name} is over {args.max_spz_mb} MB. Train with a lower --cap-max.")
    for stale in [f.name for f in out.glob("*.spz")]:
        if stale not in files:
            (out / stale).unlink(missing_ok=True)

    shutil.copyfile(args.nav / "nav.bin", out / "nav.bin")
    grid = hashlib.sha256(json.dumps(nav, sort_keys=True).encode())
    with (out / "nav.bin").open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            grid.update(block)
    floors = [{"name": f.get("name") or f"Floor {i}", "y": f["y"]} for i, f in enumerate(align["floors"], 1)]
    for floor, aligned in zip(floors, align["floors"]):
        if "code" in aligned:
            floor["code"] = aligned["code"]
    manifest = {
        "name": args.name,
        "gridId": grid.hexdigest()[:16],
        "splat": next(iter(files)),
        "splatQuaternion": [0, 0, 0, 1],
        "units": "metres", "up": "+y",
        "eyeHeight": align["camera_height_m"],
        "spawn": align["spawn"],
        "floors": floors,
        "nav": nav,
        "bounds": {"min": clip[:3], "max": clip[3:]},
    }
    manifest["storeySplats"] = list(files)
    write_json(out / "manifest.json", manifest)
    (out / "tour.json").write_text(json.dumps(tour(args.scene), separators=(",", ":")), encoding="utf-8")

    index_path = args.viewer / "public" / "scenes" / "index.json"
    index = read_json(index_path) if index_path.exists() else []
    index = [s for s in index if s["id"] != args.id]
    index.insert(0, {"id": args.id, "name": args.name})
    write_json(index_path, index)
    log(f"Exported to {out}")


if __name__ == "__main__":
    main()
