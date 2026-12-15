"""Compare separately built wings on one surveyed floor. No scene or route is edited.

python pipeline/site_map.py --plan plan.json --floor GF --out site-map.json scenes/west scenes/east

Each scene needs markers.json. The matching plan markers must share one drawing and scale.
The JSON transform maps model [x,z] metres to plan [right,down] metres, relative to its origin.
The adjacent PNG shows the mapped floor cells. Exit 1 means the survey needs review.
"""
import argparse
from itertools import combinations
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from common import read_json
from folders import floor_number
from places import LEVEL_TOLERANCE, floor_indices, point, read_scene, save_json, umeyama


def align(anchors, markers, index, height):
    if not isinstance(markers, dict):
        raise ValueError("expected markers.json keyed by marker ID")
    pairs = {}
    for key, target in anchors.items():
        marker = markers.get(key)
        if marker is None or marker["floor"] != index:
            continue
        x, y, z = marker["position"]
        if not np.isfinite(y) or abs(y - height) > LEVEL_TOLERANCE:
            raise ValueError(f"{key} is off this floor")
        pairs[key] = point([x, z]), target
    if len(pairs) < 2:
        raise ValueError("need at least two common markers on this floor")
    # Use the longest baseline for heading. The other points must not influence the fit.
    a, b = max(combinations(pairs, 2), key=lambda ab: np.linalg.norm(anchors[ab[0]] - anchors[ab[1]]))
    baseline = anchors[b] - anchors[a]
    length = np.linalg.norm(baseline)
    if length < 3:
        raise ValueError("use markers at least 3 m apart")
    transform = umeyama([pairs[a][0], pairs[b][0]], [anchors[a], anchors[b]])
    if abs(transform.scale - 1) > .03:
        raise ValueError(f"{a} to {b} disagrees with the plan by over 3%. Check scale and IDs")
    residuals = {key: float(np.linalg.norm(transform.apply(src) - dst)) for key, (src, dst) in pairs.items()}
    worst = max(residuals, key=residuals.get)
    if residuals[worst] > .5:
        raise ValueError(f"{worst} is {residuals[worst]:.2f} m off the plan using {a} and {b}")
    normal = np.array([-baseline[1], baseline[0]]) / length
    checked = any(abs((anchors[key] - anchors[a]) @ normal) >= .5 for key in pairs)
    return transform, {"baseline": [a, b], "residuals_m": residuals, "checked": checked}


def preview(path, floor, overlays, anchors, problems):
    font = ImageFont.load_default(size=18)
    if not overlays:
        image = Image.new("RGB", (550, 60), "white")
        ImageDraw.Draw(image).text((20, 18), "No usable alignment. See the JSON report.", "#8e301b", font)
        image.save(path)
        return
    unit_box = np.array([[0, 0], [1, 1], [0, 1], [1, 0]])
    corners = np.vstack([t.apply(origin + cell * unit_box * mask.shape[::-1])
                         for _, t, mask, origin, cell in overlays])
    width = 1100
    span = np.ptp(corners, axis=0)
    scale = min((width - 80) / span[0], 570 / span[1])
    height = int(scale * span[1]) + 80
    image = Image.new("RGB", (width, height + 52 + 28 * len(overlays)), "white")
    draw = ImageDraw.Draw(image)
    status = "Review required" if problems else "Marker checks passed"
    draw.text((20, 12), f"{floor}   /   {status}   /   Mapped floor cells only. No links inferred.", "#172c45", font)
    metres = max(1, int(150 / scale))
    draw.line((width - 24 - metres * scale, 24, width - 24, 24), "#172c45", 3)
    draw.text((width - 36 - metres * scale, 24), f"{metres} m", "#172c45", font, anchor="rm")
    offset = np.array([width / 2, 44 + height / 2]) - scale * (corners.max(0) + corners.min(0)) / 2
    for i, (row, t, mask, origin, cell) in enumerate(overlays):
        colour = f"hsl({(210 + i * 137) % 360},65%,37%)"
        # Pixel (0,0) represents the centre of the first cell.
        p, dx, dz = scale * t.apply(origin + cell * (np.array([[0, 0], [1, 0], [0, 1]]) + .5)) + offset
        matrix = np.column_stack([dx - p, dz - p, p])
        raster = cv2.warpAffine(mask.astype("uint8") * 195, matrix, image.size, flags=cv2.INTER_NEAREST)
        image.paste(colour, (0, 0, *image.size), Image.fromarray(raster))
        state = f"max error {max(row['residuals_m'].values()):.2f} m" if row["checked"] else "needs a third point"
        draw.text((20, height + 44 + i * 28), f"{row['name']}   /   {state}", colour, font)
    for key in sorted({k for row, *_ in overlays for k in row["residuals_m"]}):
        x, y = anchors[key] * scale + offset
        draw.ellipse((x - 4, y - 4, x + 4, y + 4), "#172c45", "white")
        draw.text((x + 5, y - 22), key, "#172c45", font, stroke_width=2, stroke_fill="white")
    image.save(path)


def site_map(plan, code, scenes, out):
    if len({scene.name for scene in scenes}) != len(scenes) or len(scenes) < 2:
        raise ValueError("use at least two different scene IDs")
    if out.suffix.lower() != ".json" or any(scene.resolve() in out.resolve().parents for scene in scenes):
        raise ValueError("choose an output JSON outside the scene folders")
    number = floor_number(code)
    matches = [f for f in plan["floors"] if floor_number(f["floor"]) == number]
    if len(matches) != 1:
        raise ValueError(f"expected a single shared drawing for {code}")
    floor = matches[0]
    unit = float(floor["metres_per_unit"])
    if not np.isfinite(unit) or unit <= 0:
        raise ValueError("set the plan scale first")
    anchors = {}
    for marker in floor["markers"]:
        key = marker["id"]
        if not isinstance(key, str) or not key.strip() or key in anchors:
            raise ValueError("use a unique ID on each marker")
        anchors[key] = point(marker["at"]) * unit
    overlays, problems = [], []
    for scene in scenes:
        try:
            floors, nav, origin, cell = read_scene(scene)
            matches = [i for i, level in enumerate(floors) if number in floor_indices([level])]
            if len(matches) != 1:
                raise ValueError(f"expected one matching floor {code}")
            index = matches[0]
            height = floors[index]["y"]
            mask = (np.abs(nav / 1000 - height) <= LEVEL_TOLERANCE).any(axis=0)
            if not mask.any() or not np.isfinite(cell) or cell <= 0:
                raise ValueError("missing walkable grid on this floor")
            markers = read_json(scene / "markers.json")
            t, fit = align(anchors, markers, index, height)
            r = int(np.ceil(.5 / cell))
            for key in fit["residuals_m"]:
                x, _, z = markers[key]["position"]
                col, line = np.floor(([x, z] - origin) / cell).astype(int)
                nearby = mask[max(0, line - r):max(0, line + r + 1), max(0, col - r):max(0, col + r + 1)]
                if not nearby.any():
                    raise ValueError(f"{key} is outside the mapped floor. Check markers.json")
            if not fit["checked"]:
                problems.append(f"{scene.name}: add a third marker at least 0.5 m off the baseline")
            row = {"id": scene.name, "name": read_json(scene / "manifest.json")["name"], "floor": index,
                   "floor_name": floors[index]["name"], "transform": vars(t), **fit}
            overlays.append((row, t, mask, origin, cell))
        except (ValueError, KeyError, OSError, TypeError, SystemExit) as exc:
            problems.append(f"{scene.name}: {exc}")
    preview(out.with_suffix(".png"), overlays[0][0]["floor_name"] if overlays else code, overlays, anchors, problems)
    save_json(out, {"version": 1, "floor": code, "metres_per_unit": unit,
                    "scenes": [row for row, *_ in overlays], "problems": problems})
    return problems


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--floor", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("scenes", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        if args.out.resolve() == args.plan.resolve():
            parser.error("choose a separate file for the result")
        errors = site_map(read_json(args.plan), args.floor, args.scenes, args.out)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.error(str(exc))
    for problem in errors:
        print(problem)
    raise SystemExit(int(bool(errors)))
