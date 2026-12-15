"""Fit a traced floor plan to an exported scene and place its named destinations.

python pipeline/places.py --scene viewer/public/scenes/office --plan plan.json
"""
import argparse
from dataclasses import dataclass
import math
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile
import unicodedata

import numpy as np
from scipy import fft, ndimage
from scipy.spatial import cKDTree

from common import log, read_json, write_json
from folders import floor_number


LEVEL_TOLERANCE = 0.25  # m from the exported floor height
FIT_CELL = 0.1  # m
STAIR_WEIGHT = 0.2
STAIR_RADIUS = 1.25  # m
DISTINCT_M = 2.5  # two solutions that move a destination this far merit comparison
AMBIGUITY_MARGIN = 0.03
PLAN_RADIUS = 0.9  # metres of disagreement requiring a manual check
WALL_CLEARANCE = 0.4  # m; doors and markers are moved onto the walkable shape at least this far from its edge
CATEGORIES = {"room", "zone", "item", "facility"}


@dataclass(frozen=True)
class Similarity:
    scale: float
    theta: float
    tx: float
    tz: float

    def apply(self, points):
        c, s = math.cos(self.theta), math.sin(self.theta)
        return self.scale * (np.asarray(points) @ np.array([[c, s], [-s, c]])) + (self.tx, self.tz)


@dataclass(frozen=True)
class Match:
    transform: Similarity
    iou: float
    score: float

    def report(self):
        return {"transform": vars(self.transform), "iou": self.iou, "score": self.score}


def point(value):
    p = np.asarray(value, dtype=float)
    if p.shape != (2,) or not np.isfinite(p).all():
        raise ValueError("expected a finite [x, y] point")
    return p


def umeyama(source, target):
    """Least-squares proper similarity from plan x/y to model x/z."""
    source, target = np.asarray(source, dtype=float), np.asarray(target, dtype=float)
    if source.shape != target.shape or source.ndim != 2 or source.shape[1] != 2 or len(source) < 2:
        raise ValueError("a similarity needs at least two paired points")
    if not np.isfinite(source).all() or not np.isfinite(target).all():
        raise ValueError("marker positions must be finite")
    a, b = source.mean(axis=0), target.mean(axis=0)
    x, y = source - a, target - b
    variance = np.sum(x * x) / len(x)
    if variance <= 0:
        raise ValueError("the plan markers occupy the same point")
    u, singular, vt = np.linalg.svd(y.T @ x / len(x))
    signs = np.array([1, np.linalg.det(u @ vt)])
    rotation = (u * signs) @ vt
    scale = float(singular @ signs / variance)
    if scale <= 0:
        raise ValueError("the marker pairs do not determine a positive scale")
    tx, tz = map(float, b - scale * (rotation @ a))
    return Similarity(scale, math.atan2(rotation[1, 0], rotation[0, 0]), tx, tz)


def walkable_shapes(floor, scale):
    shapes = []
    for shape in floor.get("walkable", []):
        points = np.array([point(p) for p in shape["points"]])
        if shape["kind"] == "corridor" and len(points) >= 2:
            radius = float(shape["width_m"]) / (2 * scale)
            if np.isfinite(radius) and radius > 0:
                shapes.append((points, radius))
                continue
        if shape["kind"] == "area" and len(points) >= 3:
            shapes.append((points, 0))
            continue
        raise ValueError("walkable shapes need a polygon or a polyline with positive width")
    return shapes


def inside(p, poly):
    x, y = p
    hit = False
    for (x1, y1), (x2, y2) in zip(poly, np.roll(poly, -1, axis=0)):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            hit = not hit
    return hit


def onto_walkable(p, shapes, inset):
    """A door or marker drawn beside a corridor or area stands on its floor. Rough plans draw corridors
    wider than their taped width, so a door on the drawn wall is moved onto the corridor it opens onto,
    keeping its place along it and its side. A point inside a traced area stays; any other goes to the
    nearest corridor (doors open onto corridors), or to the nearest area if the plan has no corridor.
    `inset` (plan units) keeps it clear of the walls."""
    if any(radius == 0 and inside(p, pts) for pts, radius in shapes):
        return p
    if any(radius for _, radius in shapes):
        shapes = [s for s in shapes if s[1]]
    best, best_d = p, math.inf
    for pts, radius in shapes:
        edges = zip(pts[:-1], pts[1:]) if radius else zip(pts, np.roll(pts, -1, axis=0))
        for a, b in edges:
            ab = b - a
            t = np.clip(np.dot(p - a, ab) / max(np.dot(ab, ab), 1e-12), 0, 1)
            c = a + t * ab
            d = float(np.linalg.norm(p - c))
            if radius:
                reach = max(radius - inset, 0)
                q = p if d <= reach else c + (p - c) * (reach / d)
                gap = max(d - reach, 0)
            else:
                q = c + (c - p) * (inset / d) if d > 0 else c
                gap = d
            if gap < best_d:
                best, best_d = q, gap
    return best


def rasterize(shapes, transform, cell, grid_origin=(0, 0)):
    """Rasterize at cell centres. Return the cropped mask and its column/row origin."""
    if not shapes:
        raise ValueError("the plan has no walkable shapes")
    shapes = [(transform.apply(points), radius * transform.scale) for points, radius in shapes]
    origin = np.asarray(grid_origin)
    boxes = [(np.floor((p.min(axis=0) - r - origin) / cell).astype(int),
              np.ceil((p.max(axis=0) + r - origin) / cell).astype(int)) for p, r in shapes]
    start = np.min([lo for lo, _ in boxes], axis=0)
    end = np.max([hi for _, hi in boxes], axis=0)
    mask = np.zeros(tuple((end - start)[::-1]), dtype=bool)
    for (points, radius), (lo, hi) in zip(shapes, boxes):
        x = origin[0] + (np.arange(lo[0], hi[0]) + 0.5) * cell
        z = origin[1] + (np.arange(lo[1], hi[1])[:, None] + 0.5) * cell
        inside = np.zeros((len(z), len(x)), dtype=bool)
        if radius:
            for a, b in zip(points[:-1], points[1:]):
                dx, dz = b - a
                length_sq = dx * dx + dz * dz
                t = np.clip(((x - a[0]) * dx + (z - a[1]) * dz) / length_sq, 0, 1) if length_sq else 0
                inside |= (x - a[0] - t * dx)**2 + (z - a[1] - t * dz)**2 <= radius**2
        else:
            for (ax, az), (bx, bz) in zip(points, np.roll(points, 1, axis=0)):
                if az != bz:
                    inside ^= ((az > z) != (bz > z)) & (x < ax + (z - az) * (bx - ax) / (bz - az))
        mask[lo[1]-start[1]:hi[1]-start[1], lo[0]-start[0]:hi[0]-start[0]] |= inside
    return mask, start


def crop_grid(mask, stair, origin, nav_cell, cell):
    rows, cols = np.where(mask | stair)
    if not len(rows):
        raise ValueError("the model has no walkable cells on this floor")
    lo = np.array([cols.min(), rows.min()])
    hi = np.array([cols.max(), rows.max()]) + 1
    stride = max(1, round(cell / nav_cell))
    size = (hi - lo + stride - 1) // stride
    crop = np.s_[lo[1]:lo[1]+size[1]*stride, lo[0]:lo[0]+size[0]*stride]

    def reduce(grid):
        view = grid[crop]
        pad = size[::-1] * stride - view.shape
        view = np.pad(view, [(0, pad[0]), (0, pad[1])])
        blocks = view.reshape(size[1], stride, size[0], stride)
        return blocks.any(axis=(1, 3))

    return reduce(mask), reduce(stair), origin + lo * nav_cell, stride * nav_cell


class AreaSearch:
    def __init__(self, model, stairs, shapes, stair_points, cell, origin, largest_scale):
        self.model = model
        self.model_area = int(model.sum())
        self.shapes, self.cell, self.origin = shapes, cell, origin
        self.stair_points = stair_points if stairs.any() else []
        if len(self.stair_points):
            self.stair_pad = math.ceil(4 * STAIR_RADIUS / cell)
            dist = ndimage.distance_transform_edt(~np.pad(stairs, self.stair_pad)) * cell
            self.stair_affinity = np.exp(-0.5 * (dist / STAIR_RADIUS)**2).astype(np.float32)
        # Bound the rotated footprint by its diameter so the model FFT is reused for every pose.
        all_points = np.concatenate([p for p, _ in shapes])
        diameter = np.linalg.norm(np.ptp(all_points, axis=0)) + 2 * max(r for _, r in shapes)
        span = math.ceil(diameter * largest_scale / cell) + 2
        self.fft_shape = tuple(fft.next_fast_len(n + span - 1, real=True) for n in model.shape)
        self.model_fft = fft.rfft2(model.astype(np.float32), s=self.fft_shape)

    def matches(self, theta, scale):
        transform = Similarity(scale, theta, 0, 0)
        footprint, start = rasterize(self.shapes, transform, self.cell)
        area = int(footprint.sum())
        if not area:
            return []
        corr = fft.irfft2(self.model_fft * fft.rfft2(footprint.astype(np.float32), s=self.fft_shape).conj(),
                         s=self.fft_shape)
        rows = np.arange(1 - footprint.shape[0], self.model.shape[0])
        cols = np.arange(1 - footprint.shape[1], self.model.shape[1])
        overlap = corr[np.ix_(rows, cols)].round().clip(0, min(area, self.model_area))
        iou = overlap / (area + self.model_area - overlap)
        score = iou.copy()
        if len(self.stair_points):
            stair_cells = np.floor(transform.apply(self.stair_points) / self.cell).astype(int) - start
            for col, row in stair_cells:
                rr, cc = rows + row + self.stair_pad, cols + col + self.stair_pad
                valid_r = np.flatnonzero((rr >= 0) & (rr < self.stair_affinity.shape[0]))
                valid_c = np.flatnonzero((cc >= 0) & (cc < self.stair_affinity.shape[1]))
                score[np.ix_(valid_r, valid_c)] += (
                    STAIR_WEIGHT / len(stair_cells) * self.stair_affinity[np.ix_(rr[valid_r], cc[valid_c])])
        score[overlap == 0] = -np.inf
        matches = []
        for _ in range(2):
            row, col = np.unravel_index(score.argmax(), score.shape)
            if not np.isfinite(score[row, col]):
                break
            tx, tz = self.origin + (np.array([cols[col], rows[row]]) - start) * self.cell
            matches.append(Match(Similarity(scale, theta, float(tx), float(tz)), float(iou[row, col]),
                                 float(score[row, col])))
            # A neighbouring sample of the same shift is not a second solution.
            radius = math.ceil(DISTINCT_M / self.cell)
            r = np.arange(max(0, row-radius), min(score.shape[0], row+radius+1))
            c = np.arange(max(0, col-radius), min(score.shape[1], col+radius+1))
            patch = score[r[0]:r[-1]+1, c[0]:c[-1]+1]
            patch[(r[:, None] - row)**2 + (c - col)**2 < (DISTINCT_M / self.cell)**2] = -np.inf
        return matches


def distinct_matches(matches, witnesses, limit):
    selected, locations = [], []
    for match in sorted(matches, key=lambda m: m.score, reverse=True):
        xy = match.transform.apply(witnesses)
        if all(np.max(np.linalg.norm(xy - other, axis=1)) >= DISTINCT_M for other in locations):
            selected.append(match)
            locations.append(xy)
            if len(selected) == limit:
                break
    return selected


def area_fit(shapes, stair_points, mask, stairs, origin, nav_cell, nominal_scale, witnesses):
    if not shapes or not mask.any():
        raise ValueError("area fit needs walkable shapes and model floor cells")
    angles = np.deg2rad(np.arange(0, 360, 5))
    scales = nominal_scale * np.linspace(0.75, 1.33, 9)
    grid = crop_grid(mask, stairs, origin, nav_cell, 2.5 * FIT_CELL)
    search = AreaSearch(grid[0], grid[1], shapes, stair_points, grid[3], grid[2], scales[-1])
    candidates = [m for theta in angles for scale in scales for m in search.matches(theta, scale)]
    seeds = distinct_matches(candidates, witnesses, 5)
    grid = crop_grid(mask, stairs, origin, nav_cell, FIT_CELL)
    search = AreaSearch(grid[0], grid[1], shapes, stair_points, grid[3], grid[2], scales[-1])
    step = scales[1] - scales[0]
    poses = set()
    for seed in seeds:
        centre = seed.transform
        for theta in centre.theta + np.deg2rad(np.arange(-5, 6)):
            for scale in centre.scale + step * np.linspace(-1, 1, 9):
                poses.add((round(theta % math.tau, 9), round(float(np.clip(scale, scales[0], scales[-1])), 12)))
    fine = [m for theta, scale in sorted(poses) for m in search.matches(theta, scale)]
    best = distinct_matches(fine, witnesses, 2)
    if not best:
        raise ValueError("the plan could not be aligned to the walkable cells")
    return best[0], best[1] if len(best) > 1 else None


def area_overlap(shapes, transform, mask, origin, cell):
    if not shapes:
        return None
    plan, start = rasterize(shapes, transform, cell, origin)
    end = start + plan.shape[::-1]
    x0, z0 = np.maximum(start, 0)
    x1, z1 = np.minimum(end, mask.shape[::-1])
    overlap = 0
    if x0 < x1 and z0 < z1:
        overlap = int((mask[z0:z1, x0:x1] & plan[z0-start[1]:z1-start[1], x0-start[0]:x1-start[0]]).sum())
    total = int(plan.sum()) + int(mask.sum()) - overlap
    return overlap / total if total else None


def with_codes(floors, floor_names):
    codes = {name: code for code, name in (floor_names or {}).items() if name}
    return [dict(f, code=f.get("code") or codes.get(f.get("name"))) for f in floors]


def scene_names(path, floors, problems=None):
    from plan_read import read_names

    roster, floor_names = read_names(path)
    if None in roster:
        return [roster[None]] * len(floors)
    indices = floor_indices(with_codes(floors, floor_names))
    by_floor = [[] for _ in floors]
    for number, names in roster.items():
        if number in indices:
            by_floor[indices[number]] = names
        elif names and problems is not None:
            problems.append(f"No scene floor for these survey places: {', '.join(names)}")
    return by_floor


def publish_roster(scene, measurements):
    path = scene / "place_names.json"
    problems = []
    try:
        names = scene_names(measurements, read_json(scene / "manifest.json")["floors"], problems)
        entries = [{"floor": i, "name": name} for i, row in enumerate(names) for name in row]
        if entries:
            save_json(path, entries)
            return problems
    except (Exception, SystemExit) as exc:
        problems.append(f"Survey place names: {exc}")
    path.unlink(missing_ok=True)
    return problems


def floor_indices(floors):
    """New manifests carry codes. Older scenes can use the standard displayed floor names."""
    by_number = {}
    ordinals = ("ground", "first", "second", "third", "fourth", "fifth", "sixth", "seventh",
                "eighth", "ninth", "tenth")
    for idx, floor in enumerate(floors):
        name = floor.get("name", "").strip().lower()
        code = floor.get("code")
        if code:
            by_number[floor_number(code)] = idx
        elif name.removesuffix(" floor") in ordinals:
            by_number[ordinals.index(name.removesuffix(" floor")) + 1] = idx
        elif match := re.fullmatch(r"(?:basement|level)\s+(-?\d+)", name):
            number = int(match[1])
            by_number[1 - abs(number) if name.startswith("basement") else 1 + number] = idx
        elif re.fullmatch(r"(?:[gfst]f|[1-9]\d*f|b[1-9]\d*)", name):
            by_number[floor_number(name)] = idx
    return by_number


def place_id(place):
    if place.get("id"):
        return str(place["id"])
    name = unicodedata.normalize("NFKD", place["name"].casefold())
    name = "".join(ch for ch in name if not unicodedata.combining(ch))
    value = re.sub(r"[\W_]+", "-", name).strip("-")
    if not value:
        raise ValueError("give the place a name with letters or numbers, or an id")
    return value


def unique_id(base, code, taken):
    """Names repeat across floors ("Stairs", "Washroom"); the floor code, then a count, keeps ids apart."""
    pid, n = base, 1
    if pid in taken:
        pid = f"{base}-{str(code).lower()}"
    while pid in taken:
        n += 1
        pid = f"{base}-{str(code).lower()}-{n}"
    taken.add(pid)
    return pid


def place_aliases(name, category, aliases):
    if category == "room" and (number := re.search(r"(\d+)\s*$", name)):
        return list(dict.fromkeys([*aliases, number[1]]))
    return aliases


def make_poi(place, floor_index, height, xy, tree, snap_max, pid=None):
    name = place["name"].strip()
    category = place["category"]
    if not name or category not in CATEGORIES:
        raise ValueError("a place needs a name and a valid category")
    aliases = place.get("aliases", [])
    if not isinstance(aliases, list) or not all(isinstance(alias, str) for alias in aliases):
        raise ValueError("aliases must be a list of strings")
    aliases = place_aliases(name, category, aliases)
    distance, index = tree.query(xy)
    flagged = distance > snap_max
    x, z = xy if flagged else tree.data[index]
    poi = {"id": pid or place_id(place), "name": name, "category": category, "aliases": aliases,
           "position": [float(x), height, float(z)], "floor": floor_index}
    return poi, {"id": poi["id"], "snapped_m": None if flagged else float(distance),
                 "nearest_m": float(distance), "flagged": bool(flagged)}


def fit_floor(floor, idx, floors, by_number, nav, origin, cell, markers, snap_max, taken, mark_anchors=()):
    height = float(floors[idx]["y"])
    mask = (np.abs(nav - height * 1000) <= LEVEL_TOLERANCE * 1000).any(axis=0)
    rows, cols = np.where(mask)
    if not len(rows):
        raise ValueError("the model has no walkable cells on this floor")
    nominal = float(floor["metres_per_unit"])
    if not np.isfinite(nominal) or nominal <= 0:
        raise ValueError("metres_per_unit must be positive")
    shapes = walkable_shapes(floor, nominal)
    stair_entries = floor.get("stairs", [])
    stairs = np.zeros_like(mask)
    for stair in stair_entries:
        destinations = stair.get("to") or [code for code in by_number if abs(idx - by_number[code]) == 1]
        for dest in destinations:
            number = floor_number(dest) if isinstance(dest, str) else dest
            if number in by_number:
                lo, hi = sorted((height, float(floors[by_number[number]]["y"])))
                stairs |= ((nav > (lo + LEVEL_TOLERANCE) * 1000) &
                           (nav < (hi - LEVEL_TOLERANCE) * 1000)).any(axis=0)

    inset = WALL_CLEARANCE / nominal
    pairs, entrances = {}, {}
    for marker in floor.get("markers", []):
        model = markers.get(marker["id"])
        if model and model.get("floor") == idx:
            x, _, z = model["position"]
            matches = entrances if marker.get("role") == "door" else pairs
            matches[marker["id"]] = (onto_walkable(point(marker["at"]), shapes, inset), point([x, z]))
    places = floor.get("places", [])
    doors = [onto_walkable(point(p["door"] if "door" in p else p["at"]), shapes, inset) for p in places]
    if mark_anchors and len(pairs) < 2:
        from plan_read import name_key

        for place, door in zip(places, doors):
            key = name_key(place["name"])
            if sum(name_key(p["name"]) == key for p in places) != 1:
                continue
            matches = [m for m in mark_anchors if m["floor"] == idx and name_key(m["name"]) == key]
            if len(matches) == 1:
                mark = matches[0]
                model = point([mark["position"][0], mark["position"][2]])
                if not any(np.allclose(door, a) or np.allclose(model, b) for a, b in pairs.values()):
                    pairs[mark["id"]] = (door, model)
    report = {"floor": floor["floor"], "floor_index": idx, "method": "markers" if len(pairs) >= 2 else "area",
              "image": None, "markers": [], "places": [], "runner_up": None, "ambiguous": False}
    if len(pairs) >= 2:
        source, target = map(np.array, zip(*pairs.values()))
        transform = umeyama(source, target)
        iou = area_overlap(shapes, transform, mask, origin, cell)
    else:
        witnesses = doors or [p for points, _ in shapes for p in points]
        best, runner = area_fit(shapes, [point(s["at"]) for s in stair_entries], mask, stairs, origin, cell,
                                nominal, np.asarray(witnesses))
        transform, iou = best.transform, best.iou
        report["score"] = best.score
        if runner:
            report["runner_up"] = runner.report()
            report["ambiguous"] = best.score - runner.score <= AMBIGUITY_MARGIN
    report.update(transform=vars(transform), iou=iou)
    report["markers"] = [{"id": marker, "residual_m": float(np.linalg.norm(transform.apply(at) - model))}
                         for marker, (at, model) in pairs.items()]
    if any(m["residual_m"] > PLAN_RADIUS for m in report["markers"]):
        report["ambiguous"] = True
        report["review"] = "the fit disagrees with a marker by more than 0.9 m"
    # A measured shared entrance corrects its own pins while retaining their order and separation.
    offsets = {marker: model - transform.apply(door) for marker, (door, model) in entrances.items()}
    tree = cKDTree(origin + (np.column_stack((cols, rows)) + 0.5) * cell)
    pois = []
    for place, xy in zip(places, transform.apply(np.asarray(doors).reshape(-1, 2))):
        marker = place.get("door_marker")
        if marker in offsets:
            xy += offsets[marker]
        poi, check = make_poi(place, idx, height, xy, tree, snap_max, unique_id(place_id(place), floor["floor"], taken))
        if marker:
            check["door_marker"] = marker
            check["door_correction_m"] = float(np.linalg.norm(offsets[marker])) if marker in offsets else None
        pois.append(poi)
        report["places"].append(check)
    return pois, report


def read_scene(scene):
    manifest = read_json(scene / "manifest.json")
    grid = manifest["nav"]
    nav = np.fromfile(scene / grid.get("file", "nav.bin"), dtype="<i2").reshape(
        grid["layers"], grid["depth"], grid["width"]).astype(np.float32)
    nav[nav == -32768] = np.nan
    return manifest["floors"], nav, point(grid["origin"]), float(grid["cell"])


def fit_plan(plan, scene, markers, snap_max=2.5, *, mark_anchors=(), existing=()):
    """Return generated POIs and a report. One failed floor leaves the other floors usable."""
    floors, nav, origin, cell = scene
    if plan.get("version") != 1 or not isinstance(plan.get("floors"), list):
        raise ValueError("expected plan version 1 with a floors list")
    if not np.isfinite(cell) or cell <= 0 or not np.isfinite(snap_max) or snap_max < 0:
        raise ValueError("nav cell size must be positive and snap-max must be finite and non-negative")
    by_number = floor_indices(floors)
    if len(by_number) < len(floors) == len(plan["floors"]):
        try:
            ordered = sorted({floor_number(fl["floor"]) for fl in plan["floors"]})
        except (Exception, SystemExit):
            ordered = []
        if len(ordered) == len(floors) and all(ordered[i] == n for n, i in by_number.items()):
            by_number = {number: idx for idx, number in enumerate(ordered)}
    reports, problems, pois = [], [], {}
    seen = set()
    for floor in plan["floors"]:
        code = floor.get("floor", "?") if isinstance(floor, dict) else "?"
        try:
            number = floor_number(code)
            if number not in by_number:
                raise ValueError("the scene has no matching floor code")
            if number in seen:
                raise ValueError("the plan lists this floor twice")
            idx = by_number[number]
            # Partial refits must not reuse a same-name pin's id on another floor.
            taken = set(pois) | {p["id"] for p in existing if p.get("floor") != idx}
            generated, report = fit_floor(floor, idx, floors, by_number, nav, origin, cell,
                                          markers, snap_max, taken, mark_anchors)
            seen.add(number)
            reports.append(report)
            pois.update((p["id"], p) for p in generated)
            if report["ambiguous"]:
                problems.append(f"{code}: " + report.get("review", "the floor plan has two plausible alignments"))
            if count := sum(p["flagged"] for p in report["places"]):
                problems.append(f"{code}: {count} plan place(s) are too far from walkable cells to snap")
        except (Exception, SystemExit) as exc:
            problems.append(f"{code}: {exc}")
            reports.append({"floor": code, "method": "failed", "transform": None, "image": None, "iou": None,
                            "runner_up": None, "ambiguous": False, "markers": [], "places": [], "error": str(exc)})
    return list(pois.values()), {"version": 1, "floors": reports, "problems": problems}


def save_json(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        write_json(temp, data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def place_scene(scene, plan_path, out=None, snap_max=2.5, floor_names=None, *, mark_anchors=None):
    out = out if out is not None else scene
    report = {"version": 1, "floors": [], "problems": []}
    try:
        out.mkdir(parents=True, exist_ok=True)
        plan = read_json(plan_path)
        marker_path = scene / "markers.json"
        markers = {}
        if marker_path.exists():
            try:
                markers = read_json(marker_path)
                if not isinstance(markers, dict):
                    raise ValueError("expected a marker dictionary")
            except (OSError, ValueError) as exc:
                report["problems"].append(f"markers.json: {exc}; used the area fit")
                markers = {}
        floors, *grid = read_scene(scene)
        model = (with_codes(floors, floor_names), *grid)
        poi_path = scene / "pois.json"
        existing = read_json(poi_path) if poi_path.exists() else []
        if not isinstance(existing, list):
            raise ValueError("pois.json must be a list of places")
        captured = {poi["id"]: poi for poi in existing if poi.get("capture_mark")}
        anchors = mark_anchors
        if anchors is None:
            anchors = [{**poi, "id": poi["capture_mark"]} for poi in captured.values()
                       if poi.get("capture_name_source") == "ocr"]
        pois, fit = fit_plan(plan, model, markers, snap_max, mark_anchors=anchors, existing=existing)
        fit["problems"].extend(report["problems"])
        report = fit
        for floor, result in zip(plan["floors"], report["floors"]):
            if result["transform"] is None or not floor.get("image"):
                continue
            try:
                source = plan_path.parent / floor["image"]
                image = f"plan-floor-{result['floor_index']}{source.suffix.lower()}"
                dest = out / image
                if source.resolve() != dest.resolve():
                    shutil.copyfile(source, dest)
                result["image"] = image
            except (OSError, TypeError, ValueError) as exc:
                report["problems"].append(f"{result['floor']}: plan image: {exc}")
        merged = {poi["id"]: poi for poi in existing}
        merged.update((poi["id"], poi) for poi in pois)
        if mark_anchors is None:
            merged.update(captured)
        if pois or out.resolve() != scene.resolve() or not poi_path.exists():
            save_json(out / "pois.json", list(merged.values()))
    except (Exception, SystemExit) as exc:
        report["problems"].append(str(exc))
    try:
        save_json(out / "plan_fit.json", report)
    except OSError as exc:
        report["problems"].append(f"could not write plan_fit.json: {exc}")
    for problem in report["problems"]:
        log(f"! places: {problem}")
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--scene", type=Path, required=True)
    ap.add_argument("--plan", type=Path, required=True)
    ap.add_argument("--snap-max", type=float, default=2.5)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    report = place_scene(args.scene, args.plan, args.out, args.snap_max)
    fitted = sum(f["transform"] is not None for f in report["floors"])
    log(f"Places: fitted {fitted} of {len(report['floors'])} plan floor(s)")


if __name__ == "__main__":
    main()
