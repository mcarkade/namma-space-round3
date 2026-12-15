"""Locate taped floor markers from logged stands. Run this file to compare printed sheets separately."""
import argparse
from collections import defaultdict
import csv
from pathlib import Path

import numpy as np

from common import read_json
from folders import parse, video_folder
from places import floor_indices, save_json, with_codes


def reconstruction(poses):
    import pycolmap
    sparse = poses / "sparse"
    return pycolmap.Reconstruction(sparse / "0" if (sparse / "0").is_dir() else sparse)


def camera_poses(poses):
    model = reconstruction(poses)
    return {im.name: (im.projection_center(), im.cam_from_world().rotation.matrix()[2])
            for im in model.images.values() if im.has_pose}


def stand(frames, cameras, end, offset, y, eye):
    # Use the extracted clip boundary even if COLMAP lost every frame of the stand.
    boundary = (max if end else min)(f["time"] for f in frames)
    samples = []
    for frame in frames:
        if abs(frame["time"] - boundary) > 2 or frame["name"] not in cameras:
            continue
        centre, forward = cameras[frame["name"]]
        norm = np.linalg.norm(forward[[0, 2]])
        if norm < .2 or abs(centre[1] - eye - y) > .75:
            continue
        xz = centre[[0, 2]] - offset * forward[[0, 2]] / norm
        if np.isfinite(xz).all():
            samples.append((frame["time"], xz))
    if not samples or np.ptp([t for t, _ in samples]) < .4:
        raise ValueError("too few mapped frames at this floor and endpoint")
    points = np.array([p for _, p in samples])
    x, z = np.median(points, axis=0)
    if np.max(np.linalg.norm(points - [x, z], axis=1)) > .20:
        raise ValueError("endpoint moved more than 20 cm from its median")
    return [x, y, z]


def combine(observations, source, problems):
    markers = {}
    for key, group in observations.items():
        indices, points = zip(*group)
        centre = np.median(points, axis=0)
        if len(set(indices)) > 1 or np.max(np.linalg.norm(points - centre, axis=1)) > .20:
            problems.append(f"{key}: inconsistent {source} positions. Check the marker ID and place it by hand.")
        elif source == "sheet" and len(group) < 2:
            problems.append(f"{key}: sheet seen in only one frame")
        else:
            markers[key] = {"floor": indices[0], "position": centre.tolist(), "source": source, "samples": len(group)}
    return markers


def distances(markers, survey, problems):
    result = []
    for length in survey.get("lengths") or []:
        if not isinstance(length, dict) or "markers" not in length or length.get("cm") is None:
            continue
        try:
            a, b = length["markers"]
            left, right = markers[a], markers[b]
            tape = float(length["cm"]) / 100
            if left["floor"] != right["floor"] or a == b or not np.isfinite(tape) or tape <= 0:
                raise ValueError("expected two different markers on one floor and a positive length")
            model = float(np.linalg.norm(np.subtract(left["position"], right["position"])))
            result.append({"markers": [a, b], "tape_m": tape, "model_m": model, "error_m": model - tape})
            if abs(model - tape) > .03 * tape:
                problems.append(f"{a} to {b}: model {model:.2f} m vs tape {tape:.2f} m. Check both markers.")
        except (KeyError, ValueError, TypeError) as exc:
            problems.append(f"Could not check marker distance {length['markers']}: {exc}")
    return result


def logged_stands(path, poses, meta, manifest, survey, problems):
    offset = float(survey["hold_offset_cm"]) / 100
    if not np.isfinite(offset) or offset < 0:
        raise ValueError("hold_offset_cm must be finite and non-negative")
    floors = with_codes(manifest["floors"], survey.get("floor_names"))
    indices = floor_indices(floors)
    clips, frames, observations = defaultdict(list), defaultdict(list), defaultdict(list)
    for frame in meta["frames"]:
        clip = frame["clip"]
        stem = frame.get("take") or Path(meta["videos"][clip - 1][0]).stem
        frames[clip, stem].append(frame)
    for clip, stem in frames:
        for key in {stem, stem.split("_")[0]}:
            clips[key.casefold()].append((clip, stem))
    cameras = camera_poses(poses)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not {"take", "start_marker", "end_marker"} <= set(reader.fieldnames or ()):
            raise ValueError("capture_log.csv needs take, start_marker and end_marker")
        for row in reader:
            if (row.get("verdict") or "").strip().lower().startswith(("reject", "fail", "refilm", "discard")):
                continue
            take = (row["take"] or "").strip()
            matches = clips.get(Path(take).stem.casefold(), [])
            for end, field in enumerate(("start_marker", "end_marker")):
                key = (row[field] or "").strip()
                if not key:
                    continue
                try:
                    if len(matches) != 1:
                        raise ValueError("take must identify exactly one input video")
                    [(clip, stem)] = matches
                    segment = parse(video_folder(stem) or "")
                    index = indices[segment[-1 if end else 1]]
                    pos = stand(frames[clip, stem], cameras, end, offset, floors[index]["y"], manifest["eyeHeight"])
                    observations[key].append((index, pos))
                except (ValueError, KeyError, SystemExit) as exc:
                    problems.append(f"{take} {field} {key}: {exc}")
    return combine(observations, "standstill", problems)


def locate_markers(scene, poses, frames_json, measurements):
    survey = read_json(measurements)
    log = measurements.with_name("capture_log.csv")
    path = scene / "markers.json"
    existing = read_json(path) if path.exists() else {}
    manual = {k: m for k, m in existing.items() if m.get("source") != "standstill"}
    problems, markers = [], {}
    if survey.get("hold_offset_cm") is not None:
        try:
            markers = logged_stands(log, poses, read_json(frames_json), read_json(scene / "manifest.json"),
                                    survey, problems)
        except (Exception, SystemExit) as exc:
            problems.append(f"Could not locate logged markers: {exc}")
    elif log.exists():
        with log.open(encoding="utf-8-sig", newline="") as stream:
            if any(row.get("start_marker") or row.get("end_marker") for row in csv.DictReader(stream)):
                problems.append("Logged markers need the measured hold_offset_cm in the survey.")
    markers.update(manual)
    if existing != markers:
        save_json(path, markers)
    return {"markers": markers, "measurements": distances(markers, survey, problems), "problems": problems}


def sheet_points(image, camera, centre, rotation, height):
    import cv2
    detector = cv2.aruco.ArucoDetector(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50))
    corners, ids, _ = detector.detectMarkers(image)
    if ids is None:
        return
    for marker, quad in zip(ids.ravel(), corners):
        if not 1 <= marker <= 12:
            continue
        xy = camera.cam_from_img(quad.reshape(4, 2).astype(float))
        rays = np.column_stack((xy, np.ones(4))) @ rotation
        if not np.all(rays[:, 1] < -.05):
            continue
        points = centre + rays * ((height - centre[1]) / rays[:, 1:2])
        sides = np.linalg.norm(points - np.roll(points, 1, axis=0), axis=1)
        if np.all(abs(sides - .169) < .05):
            yield f"M{marker}", points.mean(axis=0)


def main():
    import cv2
    ap = argparse.ArgumentParser(description=__doc__)
    for field in ("scene", "poses", "measurements", "out"):
        ap.add_argument("--" + field, type=Path, required=True)
    args = ap.parse_args()
    if args.out.resolve() == (args.scene / "markers.json").resolve():
        ap.error("Write the comparison separately from markers.json.")
    manifest, survey = read_json(args.scene / "manifest.json"), read_json(args.measurements)
    model = reconstruction(args.poses)
    heights = np.array([f["y"] for f in manifest["floors"]])
    observations, problems = defaultdict(list), []
    cv2.setNumThreads(1)
    for im in model.images.values():
        if not im.has_pose:
            continue
        centre = im.projection_center()
        delta = abs(centre[1] - manifest["eyeHeight"] - heights)
        idx = int(delta.argmin())
        if delta[idx] > .75:
            continue
        camera = model.cameras[im.camera_id]
        gray = cv2.imread(str(args.poses / "images" / im.name), cv2.IMREAD_GRAYSCALE)
        if gray is None or gray.shape != (camera.height, camera.width):
            problems.append(f"{im.name}: missing image or wrong dimensions")
            continue
        for key, pos in sheet_points(gray, camera, centre, im.cam_from_world().rotation.matrix(), heights[idx]):
            observations[key].append((idx, pos))
    sheets = combine(observations, "sheet", problems)
    report = {"markers": sheets, "measurements": distances(sheets, survey, problems), "problems": problems}
    save_json(args.out, report)
    print(f"Located {len(sheets)} sheets. Review {args.out} against the tape before using them.")


if __name__ == "__main__":
    main()
