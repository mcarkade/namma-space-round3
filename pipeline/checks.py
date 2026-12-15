"""Scale error against taped lengths that did not set the scale.

Reads a finished run (metric scene from scale.py) and the measurements file, measures in the model what
can be found without picking points by hand, and writes checks.json next to report.json:

  * landing height: each stairs entry with "flights" (steps per flight) puts its landing at
    riser x steps of the first flight above the lower floor. In the model it is the floor surface under
    the stairs cameras where they stay level for longest (the walk across the landing).
  * corridor width: for each floor's corridor video, walls are the densest bands of points left and
    right of the camera path between knee and head height, measured every 0.5 m along the corridor;
    the most common slice width counts, since doorways and openings read wider.
  * stairs width: the same, across the camera path of the stairs videos on the flights.

    python pipeline/checks.py --run work/runs/office --measurements capture/measurements.json
"""
import argparse
import re
from pathlib import Path

import numpy as np
import pycolmap
from scipy.spatial import cKDTree

from common import log, read_json, write_json
from folders import floor_number, floor_pair, parse, stairs_folder


def length_floors(value, names):
    """A shared measurement can name several floors, for example 'FF and SF'."""
    if value is None or value == "":
        return set(names)
    codes = value if isinstance(value, list) else re.split(r"\s*(?:,|&|\band\b)\s*", str(value), flags=re.I)
    display = {str(name).strip().casefold(): number for number, name in names.items()}
    matched = set()
    for code in codes:
        key = str(code).strip()
        if key.casefold() in display:
            matched.add(display[key.casefold()])
        else:
            try:
                matched.add(floor_number(key))
            except SystemExit:
                log(f"Skipping unknown floor '{key}' in a tape measurement. Check the survey.")
    return matched.intersection(names)


def walls_apart(points, cams, floor_y, step=0.5, band=(0.5, 2.0), reach=2.5):
    """Median distance between the nearest wall on each side of a straight camera path."""
    xz = cams[:, [0, 2]]
    mu = xz.mean(0)
    d = np.linalg.svd(xz - mu)[2][0]
    n = np.array([-d[1], d[0]])
    along_c = (xz - mu) @ d
    p = points[(points[:, 1] > floor_y + band[0]) & (points[:, 1] < floor_y + band[1])]
    along, lat = (p[:, [0, 2]] - mu) @ d, (p[:, [0, 2]] - mu) @ n
    widths = []
    for a in np.arange(along_c.min() + 1, along_c.max() - 1, step):
        here = np.abs(along_c - a) < step
        if not here.any():
            continue
        c = float(np.median(((xz - mu) @ n)[here]))
        s = (np.abs(along - a) < step / 2) & (np.abs(lat - c) < reach)
        sides = []
        for sign in (-1, 1):
            off = sign * (lat[s] - c)
            off = off[(off > 0.3) & (off < reach)]
            if len(off) < 15:
                break
            h, e = np.histogram(off, bins=np.arange(0.3, reach + 0.05, 0.05))
            sides.append(e[int(np.argmax(h))] + 0.025)
        if len(sides) == 2:
            widths.append(sum(sides))
    if not widths:
        return None, 0
    # Openings (doors, a stairwell, a room entrance) make a slice read wider than the walls, so the
    # width is the most common one, not the median.
    w = np.array(widths)
    h, e = np.histogram(w, bins=np.arange(w.min(), w.max() + 0.1, 0.05))
    i = int(np.argmax(h))
    near = np.abs(w - (e[i] + 0.025)) < 0.1
    return float(np.median(w[near])), int(near.sum())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", type=Path, required=True)
    ap.add_argument("--measurements", type=Path, required=True)
    args = ap.parse_args()
    meas = read_json(args.measurements)
    scene = args.run / "sfm" / "scene"
    align = read_json(scene / "alignment.json")
    level = {int(f["folder"][5:]): f["y"] for f in align["floors"]}
    name = {int(f["folder"][5:]): f.get("name", f["folder"]) for f in align["floors"]}
    frames = read_json(args.run / "frames.json")
    video = [Path(v[0]).stem for v in frames["videos"]]
    rec = pycolmap.Reconstruction(scene / "sparse")
    points = np.array([p.xyz for p in rec.points3D.values()])
    by = {f["name"]: f for f in frames["frames"]}
    capture_folders = {f.get("folder") for f in frames["frames"]}
    pose = {im.name: im.projection_center() for im in rec.images.values() if im.has_pose and im.name in by}
    checks = []

    def add(what, taped_cm, model_m, note, gate=True):
        if model_m is None:
            log(f"{what}: could not be measured in the model ({note})")
            return
        err = 100 * (model_m * 100 / taped_cm - 1)
        checks.append({"what": what, "taped_cm": taped_cm, "model_cm": round(model_m * 100, 1),
                       "error_pct": round(err, 1), "how": note, "gate": gate})
        log(f"{what}: {model_m * 100:.1f} cm in the model, {taped_cm} cm taped ({err:+.1f}%)")

    for s in meas.get("stairs", []):
        a, b = sorted(floor_pair(s["between"]))
        if a not in level or b not in level:
            log(f"Cannot check stairs {s['between']}: one or both floors are absent from the model.")
            continue
        riser = float(np.mean([r for r in s["riser_cm"] if r]))
        letter = s.get("staircase", "A")
        if not isinstance(letter, str) or not re.fullmatch(r"[A-Za-z]", letter):
            raise SystemExit(f"stairs {s['between']}: staircase must be one letter A-Z")
        folders = [f for f in (stairs_folder(a, b, letter), stairs_folder(b, a, letter)) if f in capture_folders]
        if not folders:
            # A letter with no videos is a slip in the survey: the floors still say which stairs it measured.
            folders = sorted(f for f in capture_folders if f and f.startswith("stairs") and sorted(parse(f)[1:]) == [a, b])
            if folders:
                log(f"stairs {s['between']}: no videos of staircase {letter.upper()}; checking {', '.join(folders)} instead")
        if s.get("flights") and len(s["flights"]) == 2:
            heights = []
            for f in folders:
                fr = sorted((by[n]["time"], pose[n][1]) for n in pose if by[n].get("folder") == f)
                if not fr:
                    continue
                t, y = np.array(fr).T
                # The level walk at either end (on the floors) is flatter than the landing: only stretches
                # clear of both floors' camera heights count.
                low, high = level[a] + align["camera_height_m"] + 0.3, level[b] + align["camera_height_m"] - 0.3
                best = None
                for i in range(len(t)):
                    j = np.searchsorted(t, t[i] + 4.0)
                    if j - i > 8 and low < np.median(y[i:j]) < high and (best is None or np.ptp(y[i:j]) < best[0]):
                        best = (np.ptp(y[i:j]), float(np.median(y[i:j])))
                if best:
                    heights.append(best[1] - align["camera_height_m"] - level[a])
            # The flattest stretch is the landing unless the walker paused on a tread. The two directions
            # pausing at the same height is unlikely, so only an estimate both agree on stops the build.
            taped = riser * s["flights"][0]
            agree = len(heights) == 2 and abs(heights[0] - heights[1]) * 100 < 0.1 * taped
            add(f"landing above {name[a]}", taped, float(np.median(heights)) if heights else None,
                "camera height above the level stretch of the stairs videos, minus the camera height"
                + ("" if agree else "; the two directions disagree or one is missing, so it is reported only"), gate=agree)
        if s.get("width_cm"):
            ws = []
            for f in folders:
                c = np.array([pose[n] for n in pose if by[n].get("folder") == f])
                if not len(c):
                    continue
                mid =(c[:, 1] > level[a] + align["camera_height_m"] + 0.3) & (c[:, 1] < level[b] + align["camera_height_m"] - 0.3)
                if mid.sum() < 20:
                    continue
                w, n = walls_apart(points, c[mid], float(np.median(c[mid, 1])) - align["camera_height_m"], step=0.3, reach=1.5)
                if w:
                    ws.append(w)
            add(f"stairs width, {s['between']}", s["width_cm"], float(np.median(ws)) if ws else None,
                "walls either side of the stairs camera path; weak check, the handrail can read as the wall")
    for L in meas.get("lengths", []):
        if "corridor width" not in L.get("what", "").lower():
            continue
        measured = length_floors(L.get("floor"), name)
        for k, nm in name.items():
            if k not in measured:
                continue
            c = np.array([pose[n] for n in pose if by[n].get("folder") == f"floor{k}"
                          and "corridor" in (by[n].get("take") or video[by[n]["clip"] - 1]).lower()])
            if len(c) < 20:
                continue
            w, n = walls_apart(points, c, level[k])
            add(f"corridor width, {nm}" + (" (taped value approximate)" if L.get("approximate") else ""), L["cm"], w,
                f"walls either side of the corridor camera path; most common width, {n} slices 0.5 m apart agree within 10 cm")
    write_json(args.run / "checks.json", {"checks": checks})


if __name__ == "__main__":
    main()
