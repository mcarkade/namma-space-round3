"""Suggest places from mapped video frames. Review the results in the viewer's place editor.

python pipeline/detect_places.py --scene viewer/public/scenes/office \
    --poses work/runs/office/sfm/scene --names names.txt

--poses takes the aligned, scaled COLMAP folder with sparse/ and images/. Its world coordinates
are already in viewer metres. For a scene and poses from separate builds, use matching exports.
"""
import argparse
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import re
import time
import unicodedata

import numpy as np
from scipy.spatial import cKDTree

from common import WORK, log, read_json
from places import LEVEL_TOLERANCE, make_poi, read_scene, save_json, scene_names

# Prompt, name to show, place category
OBJECTS = (
    ("washroom or toilet sign", "Washroom", "facility"),
    ("water cooler", "Water cooler", "item"),
    ("drinking water fountain", "Water cooler", "item"),
    ("fire extinguisher", "Fire extinguisher", "item"),
    ("stairs", "Stairs", "facility"),
    ("lift door", "Lift", "facility"),
    ("notice board", "Notice board", "item"),
    ("door", "Door", "room"),
    ("sofa", "Sofa", "item"),
    ("table", "Table", "item"),
)


def label_key(text):
    return "".join(ch for ch in unicodedata.normalize("NFKC", text.casefold())
                   if unicodedata.category(ch)[0] in "LMN")


def category(name):
    if re.search(r"\b(sofas?|tables?|notice boards?|water|extinguisher)\b", name, re.I):
        return "item"
    if re.search(r"\b(washrooms?|toilets?|restrooms?|wc|stairs?|staircase|lifts?|elevators?)\b", name, re.I):
        return "facility"
    return "room"


def plate(text, names):
    key = label_key(text)
    if match := names.get(key):
        return match, category(match), match
    if re.fullmatch(r"(?:room\s*)?(?:[a-z]{1,5}[ -]*)?\d{2,6}[a-z]?", text, re.I):
        name = f"Room {text}" if text.isdecimal() else text
        return name, "room", None
    for pattern, label in (
        (r"washrooms?|restrooms?|toilets?|wc", "Washroom"),
        (r"drinking water|water cooler", "Water cooler"),
        (r"lift|elevator", "Lift"),
        (r"stairs?|staircase", "Stairs"),
        (r"common room|meeting room|reception|office|library|cafeteria|auditorium|laboratory", None),
    ):
        if re.fullmatch(rf"(?:{pattern})(?:\s+\d{{1,4}})?", text, re.I):
            return label or text, category(text), None
    return None


def organizer_names(roster):
    names = {label_key(name): name for name in roster}
    aliases = defaultdict(set)
    for name in names.values():
        if match := re.search(r"\b(\d+)\s*$", name):
            aliases[match[1]].add(name)
            aliases[f"room{match[1]}"].add(name)
    return names, {**{key: next(iter(matches)) for key, matches in aliases.items() if len(matches) == 1}, **names}


def object_reader(weights, names, threshold, device):
    import torch
    from transformers import Owlv2ForObjectDetection, Owlv2Processor

    weights = str(weights.resolve())
    processor = Owlv2Processor.from_pretrained(weights, local_files_only=True, use_fast=False)
    model = Owlv2ForObjectDetection.from_pretrained(weights, local_files_only=True).eval()
    dtype = torch.float16 if device == "cuda" else torch.float32
    model = model.to(device=device, dtype=dtype)
    prompts = []
    for row in names:
        queries = {label_key(prompt): (prompt, name, kind, None) for prompt, name, kind in OBJECTS}
        queries.update({key: (name, name, category(name), name) for key, name in row.items()})
        entries = list(queries.values())
        tokens = processor(text=[f"a photo of {prompt}" for prompt, *_ in entries], return_tensors="pt").to(device)
        prompts.append((entries, tokens))

    @torch.inference_mode()
    def read(image, floor):
        entries, tokens = prompts[floor]
        pixels = processor(images=image, return_tensors="pt").pixel_values.to(device=device, dtype=dtype)
        predictions = model(pixel_values=pixels, **tokens)
        result = processor.image_processor.post_process_object_detection(
            predictions, target_sizes=[(image.height, image.width)], threshold=threshold)[0]
        boxes = result["boxes"].float()
        scores = result["scores"].float()
        labels = result["labels"]
        from torchvision.ops import batched_nms
        keep = batched_nms(boxes, scores, labels, 0.4)
        for box, score, label in zip(boxes[keep].cpu().numpy(), scores[keep].tolist(), labels[keep].tolist()):
            _, name, kind, matched = entries[label]
            yield (box[:2] + box[2:]) / 2, score, (name, kind, matched)

    return read


def sign_reader(names, threshold):
    from plan_read import rapid_ocr

    ocr = rapid_ocr()

    def read(image, floor):
        bgr = np.ascontiguousarray(np.asarray(image)[:, :, ::-1])
        for row in ocr(bgr):
            if row.confidence >= threshold and (label := plate(row.text.strip(), names[floor])):
                yield np.asarray(row.at), row.confidence, label

    return read


@dataclass
class View:
    name: str
    camera: object
    centre: np.ndarray
    rotation: np.ndarray
    floor: int


@dataclass
class Sighting:
    view: View
    ray: np.ndarray
    pixel: np.ndarray
    score: float
    label: tuple
    source: str


def views(poses, images, manifest, frames_json):
    import pycolmap

    sparse = poses / "sparse"
    if (sparse / "0").is_dir():
        sparse = sparse / "0"
    reconstruction = pycolmap.Reconstruction(sparse)
    height = np.array([f["y"] for f in manifest["floors"]])
    folders = {}
    alignment = poses / "alignment.json"
    if alignment.exists():
        for floor in read_json(alignment).get("floors", []):
            if floor.get("folder"):
                folders[floor["folder"]] = int(np.argmin(abs(height - floor["y"])))

    meta = {f["name"]: f.get("folder") for f in read_json(frames_json)["frames"]} if frames_json else {}
    available = {}
    for image in sorted(reconstruction.images.values(), key=lambda im: im.name):
        if not image.has_pose or not (images / image.name).is_file():
            continue
        centre = image.projection_center()
        floor = folders.get(meta.get(image.name))
        if floor is None:
            floor = int(np.argmin(abs(height - centre[1] + manifest["eyeHeight"])))
        available[image.name] = View(image.name, reconstruction.cameras[image.camera_id], centre,
                                     image.cam_from_world().rotation.matrix(), floor)
    if frames_json and frames_json.name == "frames.json" and any(meta.values()):
        from storeys import members, walk
        storeys, stairs = walk(frames_json.parent)
        training = set()
        for k in storeys:
            ordered = [n for n in members(storeys, stairs, k) if n in available]
            training.update(n for i, n in enumerate(ordered) if i % 8 != 0)
        available = {n: view for n, view in available.items() if n in training}
    return list(available.values())


class Floor:
    def __init__(self, height, nav, origin, cell):
        self.height, self.origin, self.cell = height, origin, cell
        self.mask = (np.abs(nav - height * 1000) <= LEVEL_TOLERANCE * 1000).any(axis=0)
        rows, cols = np.where(self.mask)
        self.tree = cKDTree(origin + (np.column_stack((cols, rows)) + 0.5) * cell)

    def hit(self, sighting, limit):
        """Find the floor or the first edge of the walkable area along a lone ray."""
        centre, ray = sighting.view.centre, sighting.ray
        if ray[1] < 0:
            limit = min(limit, (self.height - centre[1]) / ray[1])
        if limit <= 0:
            return None
        t = np.linspace(0, limit, int(np.ceil(limit / (self.cell / 2))) + 1)
        points = centre + t[:, None] * ray
        cols, rows = np.floor((points[:, [0, 2]] - self.origin) / self.cell).astype(int).T
        inside = (cols >= 0) & (cols < self.mask.shape[1]) & (rows >= 0) & (rows < self.mask.shape[0])
        inside[inside] = self.mask[rows[inside], cols[inside]]
        stops = np.flatnonzero(inside[:-1] & ~inside[1:])
        if len(stops):
            return points[stops[0]]
        return points[-1] if inside[-1] and points[-1, 1] <= self.height + self.cell else None


def clusters(group, args):
    """Fit groups of agreeing rays. Each frame can cast only one vote for a location."""
    centres = np.array([s.view.centre for s in group])
    rays = np.array([s.ray for s in group])
    rotations = np.array([s.view.rotation for s in group])
    pixels = np.array([s.pixel for s in group])
    calibration = np.array([s.view.camera.calibration_matrix()[:2, :2] /
                            max(s.view.camera.width, s.view.camera.height) for s in group])
    weights = np.array([s.score for s in group])
    frames = np.array([s.view.name for s in group])
    used = np.zeros(len(group), dtype=bool)
    nearby = cKDTree(centres).query_ball_point(centres, args.max_range * 2)
    min_angle = np.sin(np.deg2rad(args.min_angle))

    def inliers(point, ids, one_per_frame=True):
        delta = point - centres[ids]
        local = (rotations[ids] @ delta[..., None])[..., 0]
        with np.errstate(divide="ignore", invalid="ignore"):
            offsets = local[:, :2] / local[:, 2, None] - pixels[ids]
            errors = np.linalg.norm((calibration[ids] @ offsets[..., None])[..., 0], axis=1)
        valid = (local[:, 2] > 0) & (errors <= args.reprojection) & (np.linalg.norm(delta, axis=1) <= args.max_range)
        hits = np.flatnonzero(valid & ~used[ids])
        if not one_per_frame:
            return ids[hits]
        ranked = hits[np.argsort(errors[hits], kind="stable")]
        _, first = np.unique(frames[ids[ranked]], return_index=True)
        return ids[ranked[first]]

    # Test promising pairs near each camera. Agreeing rays from all nearby cameras can support the seed.
    proposals = []
    for i, hood in enumerate(nearby):
        ids = np.array(sorted(hood))
        delta = centres[ids] - centres[i]
        baseline = np.linalg.norm(delta, axis=1)
        dot = rays[ids] @ rays[i]
        denom = 1 - dot ** 2
        valid = (ids > i) & (frames[ids] != frames[i]) & (baseline >= args.min_baseline) & (denom >= min_angle ** 2)
        js = np.flatnonzero(valid)
        # Keep pair generation bounded on long takes, with partners across the available baselines.
        js = js[np.argsort(baseline[js], kind="stable")]
        js = js[np.linspace(0, len(js) - 1, min(len(js), 16), dtype=int)]
        a = delta[js] @ rays[i]
        b = np.sum(rays[ids[js]] * delta[js], axis=1)
        first = (a - dot[js] * b) / denom[js]
        second = (dot[js] * a - b) / denom[js]
        for j, t, u in zip(ids[js], first, second):
            if not (0 < t <= args.max_range and 0 < u <= args.max_range):
                continue
            point = (centres[i] + t * rays[i] + centres[j] + u * rays[j]) / 2
            support = inliers(point, ids)
            if len(support) >= max(2, args.min_frames):
                proposals.append((len(support), weights[support].sum(), i, point))

    for _, _, seed, point in sorted(proposals, key=lambda p: (-p[0], -p[1], p[2])):
        ids = np.array(sorted(nearby[seed]))
        support = inliers(point, ids)
        if len(support) < max(2, args.min_frames):
            continue
        r = rays[support]
        if np.linalg.norm(np.cross(r[:, None], r), axis=2).max() < min_angle:
            continue
        c = centres[support]
        if np.linalg.norm(c[:, None] - c, axis=2).max() < args.min_baseline:
            continue
        perpendicular = np.eye(3) - r[:, :, None] * r[:, None, :]
        point = np.linalg.lstsq(perpendicular.sum(axis=0), (perpendicular @ c[..., None]).sum(axis=0), rcond=None)[0][:, 0]
        support = inliers(point, ids)
        if len(support) >= max(2, args.min_frames):
            yield point, [group[i] for i in support]
            # Consume duplicate boxes from the same view too.
            used[inliers(point, ids, one_per_frame=False)] = True

    if args.min_frames == 1:
        for i in np.flatnonzero(~used):
            yield None, [group[i]]


def place_sightings(sightings, floors, args):
    groups = defaultdict(list)
    for s in sightings:
        groups[s.view.floor, label_key(s.label[0]), s.source].append(s)
    candidates = []
    for (index, key, source), group in groups.items():
        floor = floors[index]
        if not floor.tree.n:
            continue
        for point, support in clusters(group, args):
            if point is None:
                point = floor.hit(support[0], args.max_range)
            if point is None or point[1] < floor.height - LEVEL_TOLERANCE:
                continue
            name, kind, matched = max(support, key=lambda s: s.score).label
            frames = sorted({s.view.name for s in support})
            token = f"{index}/{key}/{source}/{frames[0]}/{point.round(1)}"
            pid = "suggested-" + sha256(token.encode()).hexdigest()[:16]
            poi, check = make_poi({"name": name, "category": kind}, index, floor.height,
                                  point[[0, 2]], floor.tree, args.snap_max, pid)
            if not check["flagged"]:
                candidates.append(dict(poi, source=source, matched_name=matched, frames_seen=len(frames),
                                       confidence=round(float(np.mean([s.score for s in support])), 3)))
    kept = []
    for poi in sorted(candidates, key=lambda p: (p["source"] != "sign", -p["frames_seen"], -p["confidence"])):
        if not any(p["floor"] == poi["floor"] and label_key(p["name"]) == label_key(poi["name"]) and
                   np.linalg.norm(np.subtract(p["position"], poi["position"])) <= args.merge_distance for p in kept):
            kept.append(poi)
    return kept


def detect(args, report):
    from PIL import Image

    args.poses = args.poses or args.scene
    args.images = args.images or args.poses / "images"
    manifest = read_json(args.scene / "manifest.json")
    floors, nav, origin, cell = read_scene(args.scene)
    maps = [Floor(f["y"], nav, origin, cell) for f in floors]
    mapped = views(args.poses, args.images, manifest, args.frames_json)
    if not mapped:
        raise ValueError("No mapped frames found. Give the aligned COLMAP scene with sparse/ and images/.")
    selected = [mapped[i] for i in np.linspace(0, len(mapped) - 1, min(len(mapped), args.max_frames), dtype=int)]
    report.update(mapped_frames=len(mapped), sampled_frames=len(selected))
    try:
        roster = scene_names(args.names, floors, report["problems"])
    except (Exception, SystemExit) as exc:
        report["problems"].append(f"Organizer names: {exc}")
        roster = [[] for _ in floors]
    names, aliases = zip(*(organizer_names(row) for row in roster))

    readers = []
    try:
        import torch
        device = "cuda" if args.device == "auto" and torch.cuda.is_available() else args.device
        if device == "auto":
            device = "cpu"
        if device == "cpu":
            torch.set_num_threads(min(torch.get_num_threads(), 4))
        readers.append(("object", object_reader(args.weights, names, args.object_score, device)))
        report["object_device"] = torch.cuda.get_device_name() if device == "cuda" else "CPU"
    except Exception as exc:
        report["problems"].append(f"Object detection: {exc}")
    try:
        readers.append(("sign", sign_reader(aliases, args.sign_score)))
        report["ocr_device"] = "CPU"
    except Exception as exc:
        report["problems"].append(f"Sign reading: {exc}")

    sightings, frame_errors = [], []
    for i, view in enumerate(selected):
        if not readers:
            break
        if i % 60 == 0:
            log(f"Place detection: frame {i + 1} of {len(selected)}")
        try:
            with Image.open(args.images / view.name) as image:
                rgb = image.convert("RGB")
            if rgb.size != (view.camera.width, view.camera.height):
                raise ValueError("image dimensions disagree with COLMAP")
        except (OSError, ValueError) as exc:
            frame_errors.append(f"{view.name}: {exc}")
            continue
        for source, reader in readers.copy():
            try:
                for uv, score, label in reader(rgb, view.floor):
                    if not (0 <= uv[0] < rgb.width and 0 <= uv[1] < rgb.height):
                        continue
                    pixel = view.camera.cam_from_img(uv.astype(float))
                    if pixel is None:
                        continue
                    ray = view.rotation.T @ np.r_[pixel, 1]
                    sightings.append(Sighting(view, ray / np.linalg.norm(ray), pixel, float(score), label, source))
            except Exception as exc:
                report["problems"].append(f"{source} detection stopped at {view.name}: {exc}")
                readers.remove((source, reader))
    if frame_errors:
        report["problems"].append(f"Could not read {len(frame_errors)} mapped frames. First error: {frame_errors[0]}")
    report["detections"] = {source: sum(s.source == source for s in sightings) for source in ("object", "sign")}
    return place_sightings(sightings, maps, args)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scene", type=Path, required=True, help="exported scene with manifest.json and nav.bin")
    ap.add_argument("--poses", type=Path, help="aligned and scaled COLMAP scene (defaults to --scene)")
    ap.add_argument("--images", type=Path, help="matching undistorted frames (defaults to images/ under --poses)")
    ap.add_argument("--frames-json", type=Path, help="the run's frames.json for floor assignment and the training split")
    ap.add_argument("--names", type=Path, help="survey JSON with place_names or one name per line for all floors")
    ap.add_argument("--out", type=Path, help="suggestions path (defaults to suggestions.json beside pois.json)")
    ap.add_argument("--report", type=Path, help="write detection counts, devices, time and problems here")
    cache = Path("/opt/cache/owlv2") if Path("/opt/cache/owlv2").is_dir() else WORK / "cache" / "owlv2"
    ap.add_argument("--weights", type=Path, default=Path(os.environ.get("NAMMA_OWLV2", cache)))
    ap.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    ap.add_argument("--max-frames", type=int, default=360)
    ap.add_argument("--min-frames", type=int, default=2, help="distinct frames per place (1 permits a floor or wall guess)")
    ap.add_argument("--object-score", type=float, default=0.2)
    ap.add_argument("--sign-score", type=float, default=0.8)
    ap.add_argument("--reprojection", type=float, default=0.025, help="max reprojection error as a share of the longer image side")
    ap.add_argument("--min-baseline", type=float, default=0.12, help="minimum camera displacement in metres")
    ap.add_argument("--min-angle", type=float, default=3.0, help="minimum angle between viewing rays in degrees")
    ap.add_argument("--max-range", type=float, default=10.0, help="max distance from a detecting camera in metres")
    ap.add_argument("--snap-max", type=float, default=1.25, help="max distance to a walkable cell in metres")
    ap.add_argument("--merge-distance", type=float, default=0.6, help="merge suggestions with the same name within these metres")
    args = ap.parse_args()
    if args.min_frames < 1 or args.max_frames < args.min_frames:
        ap.error("max-frames must be at least min-frames, and both must be positive")
    if not 0 < args.min_angle < 90 or min(args.reprojection, args.min_baseline, args.max_range) <= 0:
        ap.error("min-angle must be between 0 and 90, and geometry limits must be positive")

    start = time.monotonic()
    report = {"problems": []}
    suggestions = []
    try:
        suggestions = detect(args, report)
    except (Exception, SystemExit) as exc:
        report["problems"].append(str(exc))
    output = args.out or args.scene / "suggestions.json"
    try:
        previous = read_json(output) if output.exists() else []
        capture_marks = [p for p in previous if isinstance(p, dict) and p.get("source") == "capture_mark"]
    except (OSError, TypeError, ValueError) as exc:
        report["problems"].append(f"Could not read earlier suggestions: {exc}")
        capture_marks = []
    try:
        save_json(output, capture_marks + suggestions)
    except OSError as exc:
        report["problems"].append(f"Could not write suggestions: {exc}")
    report.update(suggestions=len(suggestions), seconds=round(time.monotonic() - start, 2))
    if args.report:
        save_json(args.report, report)
    for problem in report["problems"]:
        log(f"! Place suggestions: {problem}")
    log(f"Place suggestions: {len(suggestions)} in {report['seconds']:.1f} s")


if __name__ == "__main__":
    main()
