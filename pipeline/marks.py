"""Place capture marks from the aligned camera path and read the sign at each mark."""

import base64
import csv
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
import subprocess

import numpy as np

from arcore import poses_csv, video_seconds
from common import ffmpeg, read_json
from detect_places import Floor
from places import PLAN_RADIUS, place_aliases, read_scene, save_json, scene_names
from plan_read import MIN_CONFIDENCE, category, match_labels, name_key, rapid_ocr


@dataclass(frozen=True)
class Settings:
    interpolation_gap: float = 0.75  # seconds between the two registered frames
    nearest_window: float = 0.35     # seconds from a mark to a single registered frame
    floor_tolerance: float = 0.75    # metres between estimated feet and a floor level
    snap_max: float = 1.25           # horizontal metres to a walkable cell
    plan_radius: float = PLAN_RADIUS
    plan_margin: float = 0.25        # metres by which that place must be closer than the runner-up


def marked_takes(meta):
    for clip, (path, _) in enumerate(meta["videos"], 1):
        video = Path(path)
        marks_path = video.with_name(video.stem + "_marks.csv")
        if marks_path.exists():
            yield clip, video, marks_path


def mark_times(video, path, problems):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not {"timestamp_ns", "mark_number"} <= set(reader.fieldnames or ()):
            raise ValueError("expected timestamp_ns and mark_number columns")
        rows = list(reader)
    if not rows:
        return
    try:
        with poses_csv(video).open(encoding="utf-8-sig", newline="") as stream:
            first = int(next(csv.DictReader(stream))["timestamp_ns"])
    except (OSError, StopIteration, KeyError, TypeError, ValueError) as exc:
        problems.extend(f"{video.name} mark {row['mark_number']}: no first pose timestamp ({exc})" for row in rows)
        return
    seen = set()
    for line, row in enumerate(rows, 2):
        try:
            number = int(row["mark_number"])
            seconds = video_seconds(row["timestamp_ns"], first)
            if number < 1 or number in seen or seconds < 0:
                raise ValueError("expected a unique positive mark number and a timestamp within the take")
            seen.add(number)
        except (TypeError, ValueError) as exc:
            problems.append(f"{path.name} row {line}: {exc}")
            continue
        yield number, seconds


def registered_tracks(poses, meta):
    import pycolmap

    sparse = poses / "sparse"
    if (sparse / "0").is_dir():
        sparse /= "0"
    reconstruction = pycolmap.Reconstruction(sparse)
    centres = {image.name: image.projection_center() for image in reconstruction.images.values() if image.has_pose}
    tracks = defaultdict(dict)
    for frame in meta["frames"]:
        centre = centres.get(frame["name"])
        if centre is not None and np.isfinite(centre).all():
            tracks[frame["clip"]][frame["time"]] = centre
    return {clip: (sorted(track), [track[t] for t in sorted(track)]) for clip, track in tracks.items()}


def camera_at(seconds, times, centres, *, interpolation_gap, nearest_window):
    i = bisect_left(times, seconds)
    if i < len(times) and times[i] == seconds:
        return centres[i], "registered"
    if 0 < i < len(times) and times[i] - times[i - 1] <= interpolation_gap:
        weight = (seconds - times[i - 1]) / (times[i] - times[i - 1])
        return (1 - weight) * centres[i - 1] + weight * centres[i], "interpolated"
    nearby = range(max(0, i - 1), min(len(times), i + 1))
    closest = min(nearby, key=lambda j: abs(times[j] - seconds), default=None)
    if closest is not None and abs(times[closest] - seconds) <= nearest_window:
        return centres[closest], "nearest"
    return None, None


def snap_mark(centre, eye_height, floors, nav, *, floor_tolerance, snap_max):
    feet = centre[1] - eye_height
    idx = min(range(len(floors)), key=lambda i: abs(floors[i].height - feet))
    floor = floors[idx]
    if abs(floor.height - feet) > floor_tolerance:
        raise ValueError("camera is between walkable floor levels")
    distance, cell_index = floor.tree.query(centre[[0, 2]])
    if not np.isfinite(distance) or distance > snap_max:
        raise ValueError(f"no walkable cell on this floor within {snap_max:g} m")
    x, z = floor.tree.data[cell_index]
    col, row = np.floor((np.array([x, z]) - floor.origin) / floor.cell).astype(int)
    heights = nav[:, row, col]
    height = heights[np.nanargmin(abs(heights - floor.height * 1000))] / 1000
    return idx, [float(x), float(height), float(z)]


def frame_at(video, seconds, info):
    import cv2
    from frames import SDR_FILTERS

    start = seconds + info["start_offset"]
    cmd = [ffmpeg(), "-v", "error", "-ss", f"{start:.9f}", "-i", str(video), "-map", f"0:{info['index']}"]
    if info["hdr"]:
        cmd += ["-vf", ",".join(SDR_FILTERS)]
    cmd += ["-frames:v", "1", "-c:v", "mjpeg", "-q:v", "2", "-threads", "1", "-f", "image2pipe", "-"]
    result = subprocess.run(cmd, capture_output=True)
    if result.returncode or not result.stdout:
        raise ValueError(result.stderr.decode(errors="replace").strip() or "no video frame at this time")
    image = cv2.imdecode(np.frombuffer(result.stdout, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("could not decode the extracted video frame")
    return image


def thumbnail(image):
    import cv2

    long_edge = max(image.shape[:2])
    if long_edge > 360:
        image = cv2.resize(image, None, fx=360 / long_edge, fy=360 / long_edge, interpolation=cv2.INTER_AREA)
    ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 75])
    if not ok:
        raise ValueError("could not encode the place thumbnail")
    return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")


def sign_name(labels, names):
    if not names:
        return None
    matches, _, _ = match_labels([row for row in labels if row.confidence >= MIN_CONFIDENCE], names)
    if len(matches) == 1:
        name = matches[0][0]
        if sum(name_key(n) == name_key(name) for n in names) == 1:
            return name
    return None


def collect_marks(scene, poses, frames_json, names_path, settings, problems):
    from common import log
    from frames import probe

    meta = read_json(frames_json)
    timed = []
    for clip, video, path in marked_takes(meta):
        try:
            times = list(mark_times(video, path, problems))
            if times:
                timed.append((clip, video, times))
        except (OSError, ValueError) as exc:
            problems.append(f"{path.name}: {exc}")
    if not timed:
        return []

    tracks = registered_tracks(poses, meta)
    eye_height = read_json(scene / "manifest.json")["eyeHeight"]
    floors, nav, origin, cell = read_scene(scene)
    maps = [Floor(f["y"], nav, origin, cell) for f in floors]
    names, recognize = (), None
    if names_path:
        try:
            names = scene_names(names_path, floors, problems)
            if any(names):
                recognize = rapid_ocr()
        except (Exception, SystemExit) as exc:
            problems.append(f"Place mark sign reading: {exc}")

    placed = []
    for clip, video, times in timed:
        log(f"Place marks: {video.name}, {len(times)} to place")
        info = None
        for number, seconds in times:
            label = f"{video.name} mark {number}"
            centre, method = camera_at(seconds, *tracks.get(clip, ((), ())),
                                       interpolation_gap=settings.interpolation_gap,
                                       nearest_window=settings.nearest_window)
            if centre is None:
                problems.append(f"{label}: no registered camera frame close to {seconds:.3f} s")
                continue
            try:
                idx, pos = snap_mark(centre, eye_height, maps, nav, floor_tolerance=settings.floor_tolerance,
                                     snap_max=settings.snap_max)
            except ValueError as exc:
                problems.append(f"{label}: {exc}")
                continue

            mark = {"id": f"capture-mark-{clip:02d}-{video.stem.lower()}-{number}", "take": video.name, "number": number,
                    "time_s": seconds, "method": method, "floor": idx, "position": pos}
            placed.append(mark)
            try:
                if info is None:
                    info = probe(video)
                image = frame_at(video, seconds, info)
                mark["thumbnail"] = thumbnail(image)
            except (Exception, SystemExit) as exc:
                problems.append(f"{label}: could not read its video frame ({exc})")
                continue
            if recognize and names[idx]:
                try:
                    if name := sign_name(recognize(image), names[idx]):
                        mark.update(name=name, name_source="ocr")
                except Exception as exc:
                    problems.append(f"{label}: sign reading failed ({exc})")
    return placed


def plan_name(mark, plan_pois, *, radius, margin):
    x, _, z = mark["position"]
    ranked = sorted(((float(np.hypot(p["position"][0] - x, p["position"][2] - z)), p)
                     for p in plan_pois if p["floor"] == mark["floor"]), key=lambda entry: entry[0])
    if ranked and ranked[0][0] <= radius and (len(ranked) == 1 or ranked[1][0] - ranked[0][0] > margin):
        return ranked[0][1]
    return None


def name_from_plan(marks, plan_pois, fit, settings):
    reliable = {p["id"] for floor in fit["floors"] if floor["transform"] and not floor["ambiguous"]
                for p in floor["places"] if not p["flagged"]}
    candidates = [p for p in plan_pois if p["id"] in reliable]
    named = {(mark["floor"], name_key(mark["name"])) for mark in marks if "name" in mark}
    picks = []
    for mark in marks:
        if "name" not in mark and (poi := plan_name(mark, candidates, radius=settings.plan_radius,
                                                  margin=settings.plan_margin)):
            if (poi["floor"], name_key(poi["name"])) not in named:
                picks.append((mark, poi))
    counts = Counter(poi["id"] for _, poi in picks)
    for mark, poi in picks:
        if counts[poi["id"]] == 1:
            mark.update(name=poi["name"], name_source="plan", plan_id=poi["id"])


def write_places(scene, suggestions, marks, fit):
    if not marks:
        return
    pois_path = scene / "pois.json"
    existing = read_json(pois_path) if pois_path.exists() else []
    plan_ids = {p["id"] for floor in fit["floors"] for p in floor["places"]}
    pois = {p["id"]: p for p in existing if not p.get("capture_mark")}
    plan_pois = [p for p in pois.values() if p["id"] in plan_ids]
    counts = Counter((m["floor"], name_key(m["name"])) for m in marks if "name" in m)
    for i, mark in enumerate(marks, 1):
        pid, floor = mark["id"], mark["floor"]
        plan = None
        if "name" in mark:
            matches = [p for p in plan_pois if p["floor"] == floor and
                       (p["id"] == mark.get("plan_id") if "plan_id" in mark else
                        name_key(p["name"]) == name_key(mark["name"]))]
            plan = matches[0] if len(matches) == 1 else None
            if len(matches) > 1 or counts[floor, name_key(mark["name"])] > 1:
                mark["review"] = "Several pins or marks share this name"
            elif plan and np.linalg.norm(np.subtract(plan["position"], mark["position"])) > PLAN_RADIUS:
                mark["review"] = "The sign and plan positions disagree"
        if "name" in mark and "review" not in mark:
            if plan:
                pid = plan["id"]
            name = mark["name"]
            kind = plan["category"] if plan else category(name)
            aliases = place_aliases(name, kind, plan["aliases"] if plan else [])
            pois[pid] = {"id": pid, "name": name, "category": kind, "aliases": aliases,
                         "position": mark["position"], "floor": floor, "capture_mark": mark["id"],
                         "capture_name_source": mark["name_source"]}
        else:
            suggestions.append({"id": pid, "name": mark.get("name", f"Place mark {i}"), "category": "room", "aliases": [],
                                "position": mark["position"], "floor": floor, "source": "capture_mark",
                                **({"thumbnail": mark["thumbnail"]} if "thumbnail" in mark else {})})
    if existing or pois:
        save_json(pois_path, list(pois.values()))
