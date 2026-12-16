"""Namma Space: phone video in, walkable web scene out.

    python pipeline/run.py raw_capture/R*.MOV --measurements measurements.json --id office --name "Office"
    python pipeline/run.py raw_capture/R*.MOV --id office --check     # quick on-site check, camera poses only

Videos are named by floor: R<nn>_<floor>_<Room> and R<nn>_Stairs[letter]_<from>-<to> (see folders.py). The
measurements file is the taped survey. The floor-to-floor height sets the scale; a single floor takes it
from the taped camera height. The file also names the floors. Each floor is trained on its own and the
walkable map is built over all of them.

Stages: frames -> sfm -> align -> scale -> train -> nav -> export, then the walkcheck, the scale checks
against taped lengths (checks.py) and report.json in the run folder. Each stage writes its results under
--work (default work/runs/<id>) and is skipped next time if its output exists, so an interrupted run
carries on where it stopped. Different clips or --fps start again from frames. --redo STAGE reruns that
stage and everything after it. The runner also remembers mapping, scaling and training settings in
resume.json. A change restarts at the earliest affected stage.

Gates. Before training: the floors must come out at the taped spacing, no camera path may jump
(foldcheck.py) or move differently from the phone's own tracking where the capture app recorded it
(arcore.py), the two takes of a staircase must land on the same stairs (staircheck.py), and enough frames
must be placed (95% of all, 90% of each video group). A map that fails
these checks is matched again up to --map-tries times in all. Use --budget-minutes to avoid spending
the training allowance on another mapping attempt once a usable map exists. Before publishing, the export goes to
<work>/stage/public/scenes/<id>, and is copied into the viewer only if the walker reaches 95% of the filmed
path and the landing height is within 10% of the tape. --publish-anyway overrides the placement and
publishing gates, keeps the best available scaled map if every attempt was rejected, and retries a failed
floor once with lighter settings. Missing scores and failed checks go in report.json. Building still
needs at least one usable map, a taped scale and a trained model for each retained floor.

Exit codes: 2 wrong arguments or an incomplete survey, 3 floors mapped at different sizes, 4 a camera
path jumps, 5 --check found parts to film again, 6 too few
frames placed, 7 the finished scene failed its checks and was not published, 8 a staircase is built twice
and 9 no usable geometry. The on-site check does one solve. Full builds retry geometry failures.

--check stops after camera poses at low resolution and reports the parts of the capture (clip and time)
that are blurry, could not be placed or jump, so they can be filmed again before leaving the site.

--plan plan.json places the named destinations after export, in the published scene. Fit problems
are listed in report.json, and the scene stays available for hand tagging.
--detect-places also suggests places from mapped frames; --names names.txt supplies organizer names, one per line.
"""
import argparse
import os
import math
import platform
import re
import shutil
import subprocess
import sys
import time
from copy import copy
from pathlib import Path

from common import NO_GEOMETRY, REPO, WORK, log, read_json, remove, run, video_inputs, write_json

PY = sys.executable
HERE = Path(__file__).resolve().parent
STAGES = ["frames", "sfm", "align", "scale", "train", "nav", "export"]
MINUTES = {}   # stage -> minutes, for report.json
PROVISIONAL_HEIGHT = 1.30   # m; only the starting scale, replaced by the survey
TRAIN_FPS = 3.0   # frames per second of video kept for training; poses use more so neighbours overlap


def resume_from(args, name):
    """Keep downstream outputs invalid after an interruption, even during an explicit --redo."""
    if getattr(args, "retrying_map", False):
        name = "train"  # the saved map is still usable if the fresh match is interrupted
    path = args.work / "resume.json"
    temporary = path.with_suffix(".tmp")
    write_json(temporary, {"settings": args.settings, "redo": name, "minutes": MINUTES})
    temporary.replace(path)


def configure_resume(args, videos, width, survey):
    path = args.work / "resume.json"
    saved = read_json(path) if path.exists() else {}
    previous = saved.get("settings", {})
    stamps = []
    for video in videos:
        poses = video.with_name(video.stem + "_poses.csv")
        stamps.append(poses.stat().st_mtime_ns if poses.exists() else None)
    if args.camera_groups:
        # Part of the feature key, so --reuse-matches cannot reuse another lens assignment.
        stamps.append({"camera_groups": args.camera_groups})
    args.settings = {
        "frames": [p.stat().st_mtime_ns for p in videos] + args.sections,
        "sfm": [args.people, stamps, os.environ.get("NAMMA_COLMAP_CPU") == "1", args.map_every, args.train_max],
        "align": {k: survey.get(k) for k in ("floor_names", "camera_height_cm", "stairs")},
        "train": [args.steps, args.cap_max, args.data_factor, args.patch_size, args.grid],
        "export": [args.id, args.name, 2],  # v2 splits the filmed path at camera jumps
    }
    # Preserve the cache keys of unmodified release kits.
    if "stepped_floor" in survey:
        args.settings["align"]["stepped_floor"] = survey["stepped_floor"]
    if args.train_every is not None:
        args.settings["sfm"].append(args.train_every)
    if args.schedule_steps != 30000:
        args.settings["train"].append(args.schedule_steps)
    if args.max_spz_mb != 80:
        args.settings["export"].append(args.max_spz_mb)
    redo = [s for s in (args.redo, saved.get("redo")) if s]
    redo.extend(s for s, v in args.settings.items() if s in previous and previous[s] != v)
    old = args.work / "frames.json"
    if old.exists() and "frames" not in redo:
        o = read_json(old)
        if [o["videos"], o["fps"], o["width"], o["dense"]] != [video_inputs(args.videos), args.fps, width, args.dense or []]:
            redo.append("frames")
    if redo:
        args.redo = min(redo, key=STAGES.index)
        log(f"Restarting from {args.redo} after a change, interruption or --redo.")
    for stage_name, minutes in saved.get("minutes", {}).items():
        if not forced(args, stage_name.split()[0]):
            MINUTES[stage_name] = minutes
    if args.redo == "frames" or (previous and previous["sfm"][:3] != args.settings["sfm"][:3]):
        args.reuse_matches = False


def stage(name, args, done, cmd):
    """Run a stage unless its output exists. Once a stage runs, every later stage runs too."""
    if done.exists() and not forced(args, name):
        if name not in ("align", "scale") or map_json_ok(done, ("floors",) if name == "align" else ()):
            log(f"{name}: already done ({done})")
            return
        log(f"Rebuilding incomplete {done.name}.")
    args.ran = True
    resume_from(args, name)
    if name == "sfm" and not getattr(args, "retrying_map", False):
        (args.work / "map_attempts.json").unlink(missing_ok=True)
    log(f"=== {name} ===")
    t = time.time()
    try:
        run([PY, HERE / f"{cmd[0]}.py", *cmd[1:]], args.work / "pipeline.log")
    finally:
        MINUTES[name] = MINUTES.get(name, 0) + (time.time() - t) / 60
    last = "align" if args.check else "export"
    resume_from(args, None if name == last else STAGES[STAGES.index(name) + 1])
    log(f"{name} took {(time.time() - t) / 60:.1f} min")


def forced(args, name):
    return args.ran or (args.redo and STAGES.index(name) >= STAGES.index(args.redo))


def check_survey(ap, args):
    """Check the same measurements that the laptop checks when packing."""
    from survey import validate
    if not args.measurements:
        ap.error("--measurements (the taped survey) is needed")
    meas = read_json(args.measurements)
    try:
        validate(meas, args.floors)
    except (ValueError, SystemExit) as exc:
        ap.error(f"{args.measurements}: {exc}")
    return meas


def check_paths(w, scene, frames_json, publish_anyway=False, failures=None):
    """Flag jumps, phone tracking disagreements and staircases placed twice for the retry decision."""
    failed = [] if failures is None else failures
    for report in PATH_REPORTS.values():
        (w / report).unlink(missing_ok=True)
    for tool, report in PATH_REPORTS.items():
        try:
            run([PY, HERE / f"{tool}.py", "--scene", scene, "--frames-json", frames_json,
                 "--out", w / report], w / "pipeline.log")
        except SystemExit as exc:
            if not publish_anyway:
                raise
            if exc.code in (4, 8):
                if exc.code not in failed:
                    failed.append(exc.code)
                continue
            (w / report).unlink(missing_ok=True)
            NOTES.append(f"{tool} could not check the camera path. See pipeline.log.")
    if (w / PATH_REPORTS["staircheck"]).exists():
        NOTES.extend(n for n in read_json(w / PATH_REPORTS["staircheck"])["warnings"] if n not in NOTES)
    if failed:
        raise SystemExit(failed[0])


PATH_REPORTS = {"foldcheck": "path_check.json", "arcore": "arcore_check.json", "staircheck": "stair_check.json"}
PATH_FIELDS = {"foldcheck": ("problems",), "arcore": ("takes", "problems"), "staircheck": ("staircases", "warnings")}
MAP_REJECTED = {3: "the floors came out at different sizes", 4: "a camera path jumps or disagrees with the phone",
                8: "a staircase is built twice, with the walk up and the walk down placed apart"}
PLACED_MIN = 0.95        # of all frames; 97.8% on the hostel map (every CPU run alike), 98.9% with GPU matching
PLACED_PART_MIN = 0.90   # each clip or timed section, including short branches on the same floor
PATH_REACHED_MIN = 0.95  # of the filmed path within 0.7 m of floor the walker reaches; 100% in every shipped scene
LANDING_ERROR_MAX = 10   # % against the taped riser x steps; the strong independent check of the scale


def expected_minutes(frames_json, map_tries):
    """Planning estimate. One refinement mapped the hostel in 100 min with 12 CPU cores (speedH,
    team/experiments.md). Keep the earlier matching and training allowances until timed on the H100."""
    from folders import parse
    frames = read_json(frames_json)["frames"]
    storey = {}
    for f in frames:
        k = parse(f["folder"])
        for n in ([k[1]] if k[0] == "floor" else k[1:]):
            storey[n] = storey.get(n, 0) + 1
    floors = {parse(f["folder"])[1] for f in frames if f["folder"].startswith("floor")}
    match = 39 * len(frames) / 5920
    mapping = 100 * max(storey.values()) / 3466
    once = 5 + match + mapping + finish_allowance(len(floors))
    return once, once + (map_tries - 1) * (match + mapping)


def finish_allowance(floors):
    """Planning allowance in minutes, per-floor training plus navigation and export."""
    return 40 * floors + 10


def retry_fits(args, previous_minutes, now):
    """Never interrupt a running stage. Leave time to train when a scaled map is already usable."""
    if not getattr(args, "budget_minutes", None):
        return True
    remaining = args.budget_minutes - (now - args.started) / 60
    reserve = finish_allowance(len(args.floors))
    if remaining >= previous_minutes + reserve:
        return True
    log(f"About {remaining:.1f} minutes left. A rematch took {previous_minutes:.1f} minutes. "
        f"Reserving {reserve} minutes for training and export.")
    return False


def how(attempt):
    return "first mapping" if attempt == 1 else "matching and mapping again"


def take_coverage(frames, sfm):
    """Keep separate walks on the same floor visible, including sections of one long recording."""
    lost = set(sfm["unregistered"])
    files = {i: Path(path).name for i, (path, _) in enumerate(frames.get("videos", []), 1)}
    counts = {}
    for f in frames["frames"]:
        clip, section = f.get("clip"), f.get("take")
        key = (clip, section, f.get("folder"))
        if key not in counts:
            label = f"clip {clip}" if clip else f.get("folder", "?")
            if section or clip in files:
                label += f" ({section or files[clip]})"
            counts[key] = {"take": label, "placed": 0, "of": 0}
        counts[key]["placed"] += f["name"] not in lost
        counts[key]["of"] += 1
    return list(counts.values())


def placement_problems(w, coverage_only=False):
    """Check the whole map and each walk. Every section belongs to exactly one floor or stair direction."""
    sfm = read_json(w / "sfm" / "sfm_report.json")
    frames = read_json(w / "frames.json")
    problems = [] if coverage_only else list(sfm.get("problems", []))
    if sfm["registered_fraction"] < PLACED_MIN:
        problems.append(f"placed {100 * sfm['registered_fraction']:.1f}% of frames (at least {100 * PLACED_MIN:.0f}% needed)")
    if sfm["models"] > 1:
        problems.append(f"the map broke into {sfm['models']} pieces")
    for row in take_coverage(frames, sfm):
        if row["placed"] < PLACED_PART_MIN * row["of"]:
            problems.append(f"{row['take']}: placed {row['placed']} of {row['of']} frames "
                            f"(at least {100 * PLACED_PART_MIN:.0f}% needed)")
    return problems


def acceptance_problems(walk, checks):
    """The exported scene must let a visitor walk where the capture walked, at the taped scale."""
    problems = []
    path = walk and walk.get("filmed_path")
    if walk is not None and not path:
        problems.append("the walkcheck found no filmed path (tour.json) to check")
    elif path and path["fraction"] < PATH_REACHED_MIN:
        problems.append(f"the walker reaches {100 * path['fraction']:.1f}% of the filmed path (at least "
                        f"{100 * PATH_REACHED_MIN:.0f}% needed); unreached points: {path['missed'][:5]}")
    for s in (walk or {}).get("stairs_takes") or []:
        if not s["connected"]:
            problems.append(f"take {s['take']} ({s['from']} to {s['to']}): a walker cannot follow these stairs from "
                            f"{s['start']} to {s['end']}, so routes go by other stairs")
    for c in checks:
        if c["what"].startswith("landing above") and c.get("gate", True) and abs(c["error_pct"]) > LANDING_ERROR_MAX:
            problems.append(f"{c['what']}: {c['error_pct']:+.1f}% against the tape (at most {LANDING_ERROR_MAX}%)")
    return problems


def publish(staged, out, scene_id, name, work):
    """Keep authored places only when the scene still uses their coordinate system."""
    out.mkdir(parents=True, exist_ok=True)
    previous = None
    placed = [out / f for f in ("pois.json", "plan_fit.json") if (out / f).is_file()]
    if placed:
        old_manifest = out / "manifest.json"
        old_grid = read_json(old_manifest).get("gridId") if map_json_ok(old_manifest) else None
        new_grid = read_json(staged / "manifest.json").get("gridId")
        if new_grid and old_grid != new_grid:
            previous = work / f"previous-places-{time.time_ns()}"
            previous.mkdir(parents=True)
            for file in placed:
                shutil.move(file, previous / file.name)
            log(f"Walkable map changed. Saved previous places in {previous}. Review the new entrances.")
    for f in staged.iterdir():
        if f.is_file() and f.name != "suggestions.json":
            shutil.copyfile(f, out / f.name)
    made = {f.name for f in staged.glob("*.spz")}
    for stale in out.glob("*.spz"):
        if stale.name not in made:
            stale.unlink()
    index_path = out.parent / "index.json"
    index = read_json(index_path) if index_path.exists() else []
    write_json(index_path, [{"id": scene_id, "name": name}] + [s for s in index if s["id"] != scene_id])
    log(f"Published to {out}")
    return previous


def place_from_plan(scene, plan, measurements, mark_anchors=None):
    try:
        from places import place_scene

        # Resumed exports may predate the manifest's floor codes.
        names = read_json(measurements).get("floor_names", {})
        return place_scene(scene, plan, floor_names=names, mark_anchors=mark_anchors)
    except (Exception, SystemExit) as exc:
        log(f"! places: {exc}")
        return {"floors": [], "problems": [str(exc)]}


def capture_places(args, work, poses, staged, published):
    report = {"marks": [], "problems": []}
    problems = report["problems"]
    marks = []
    try:
        from marks import Settings, collect_marks

        settings = Settings()
        names = args.names or getattr(args, "measurements", None)
        marks = collect_marks(staged, poses, work / "frames.json", names, settings, problems)
    except (Exception, SystemExit) as exc:
        problems.append(f"Could not read capture marks: {exc}")

    fit = {"floors": [], "problems": []}
    if args.plan:
        anchors = [m for m in marks if "name" in m] if marks else None
        fit = place_from_plan(published, args.plan, args.measurements, anchors)
    if marks:
        try:
            from marks import name_from_plan, write_places
            from places import save_json

            if fit["floors"] and (published / "pois.json").exists():
                name_from_plan(marks, read_json(published / "pois.json"), fit, settings)
            suggestion_path = staged / "suggestions.json"
            detections = read_json(suggestion_path) if suggestion_path.exists() else []
            suggestions = []
            write_places(published, suggestions, marks, fit)
            if suggestions:
                save_json(suggestion_path, suggestions + detections)
        except (Exception, SystemExit) as exc:
            problems.append(f"Could not publish capture marks: {exc}")
    report["marks"] = [{k: v for k, v in mark.items() if k != "thumbnail"} for mark in marks]
    for p in problems:
        log(f"! {p}")
    return report, [f"Plan places: {p}" for p in fit["problems"]]


def suggest_places(args, work, poses, scene):
    result_path = work / "detection_report.json"
    try:
        (scene / "suggestions.json").unlink(missing_ok=True)
        if not args.detect_places:
            return {"problems": []}
        result_path.unlink(missing_ok=True)
        cmd = [PY, HERE / "detect_places.py", "--scene", scene, "--poses", poses,
               "--frames-json", work / "frames.json", "--report", result_path]
        if names := args.names or getattr(args, "measurements", None):
            cmd += ["--names", names]
        run(cmd, work / "pipeline.log")
        return read_json(result_path)
    except (Exception, SystemExit) as exc:
        problem = f"Place detection could not finish ({exc}). See pipeline.log."
        log(f"! {problem}")
        return {"problems": [problem]}


def publish_suggestions(staged, published):
    try:
        source = staged / "suggestions.json"
        target = published / source.name
        if source.exists():
            shutil.copyfile(source, target)
        else:
            target.unlink(missing_ok=True)
    except OSError as exc:
        problem = f"Could not publish place suggestions: {exc}"
        log(f"! {problem}")
        return [problem]
    return []


def map_json_ok(path, lists=()):
    try:
        data = read_json(path)
        return isinstance(data, dict) and all(isinstance(data.get(key), list) for key in lists)
    except (OSError, ValueError):
        return False


def complete_map(w):
    """The SfM report is written last, but it can outlive the undistorted images or sparse model."""
    scene = w / "sfm" / "scene"
    try:
        sfm = read_json(w / "sfm" / "sfm_report.json")
        if not sfm["registered"]:
            return False
        if "training_images" in sfm:
            for name in ("cameras.bin", "images.bin", "points3D.bin"):
                if not (scene / "sparse" / name).stat().st_size:
                    return False
            images = scene / "images"
            listing = w / "sfm" / "train_list.txt"
            names = (listing.read_text(encoding="utf-8").splitlines() if listing.exists()
                     else [p.name for p in images.iterdir()])
            if len(names) != sfm["training_images"] or not all((images / name).stat().st_size for name in names):
                return False
        return True
    except (OSError, ValueError, TypeError, KeyError):
        return False


def previous_attempts(w, file=None):
    file = file or w / "map_attempts.json"
    if file.exists():
        try:
            rows = read_json(file)
            if isinstance(rows, list) and rows and all(r["attempt"] == n and (r["rejected"] is None or "exit" in r)
                                                       for n, r in enumerate(rows, 1)):
                return rows
        except (ValueError, TypeError, KeyError):
            pass
        log("Incomplete mapping history. Checking the current map again.")
    return []


def recover_map(w):
    """Recover a parked map and its own reports together if a retry was interrupted."""
    rows = previous_attempts(w)
    if not rows:
        for backup in sorted((w / "map_attempts").glob("*/saved/history.json"), reverse=True):
            if not (backup.parent / "scene").is_dir():
                continue
            known = previous_attempts(w, backup)
            if known and str(chosen_map(known)["attempt"]) == backup.parent.parent.name:
                rows = known
                write_json(w / "map_attempts.json", rows)
                break
    if rows and chosen_map(rows).get("selected"):
        move_map(w, chosen_map(rows), restore=True)


def chosen_map(rows):
    return next((r for r in rows if r.get("selected")), rows[-1])


def map_reports(w, row, restore=False):
    keep = w / "map_attempts" / str(row["attempt"])
    keep.mkdir(parents=True, exist_ok=True)
    for file in [w / "sfm" / "sfm_report.json", *(w / name for name in PATH_REPORTS.values())]:
        src, dst = file, keep / file.name
        if restore:
            src, dst = dst, src
        if src.exists():
            shutil.copyfile(src, dst)
        else:
            dst.unlink(missing_ok=True)


def move_map(w, row, restore=False):
    """Park one scaled map while rematching. Move its images on the same disk, never duplicate them."""
    keep = w / "map_attempts" / str(row["attempt"])
    saved = keep / "saved"
    if (saved / "scene").exists() != restore:
        return
    live = w / "sfm"
    if restore:
        map_reports(w, row, restore=True)
    else:
        saved.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(w / "map_attempts.json", saved / "history.json")
    items = ("scene", "sparse", "train_list.txt")
    for name in reversed(items) if restore else items:
        src, dst = (saved / name, live / name) if restore else (live / name, saved / name)
        if src.exists():
            if restore:
                remove(dst)
            src.rename(dst)
    if restore:
        (saved / "history.json").unlink(missing_ok=True)


def fallback_rank(w, row):
    """Compare rejected maps only. Prefer more floors, fewer failed checks, then smaller measured errors."""
    scene = w / "sfm" / "scene"
    gaps = []
    spread = read_json(scene / "scale.json").get("floors_disagree_pct") or 0
    for name in PATH_REPORTS.values():
        file = w / name
        if file.exists():
            report = read_json(file)
            for problem in report.get("problems", []):
                if "metres" in problem:
                    gaps.append(problem["metres"])
                elif "phone_metres_per_map_metre" in problem:
                    spread = max(spread, round(100 * abs(1 - problem["phone_metres_per_map_metre"]), 1))
            gaps.extend(j["apart_m"] for j in report.get("staircases", []) if j["result"] == "apart")
    row["floors"] = len(read_json(scene / "alignment.json")["floors"])
    row["largest_gap_m"] = max(gaps, default=0)
    row["spread_pct"] = spread
    sfm = read_json(w / "sfm" / "sfm_report.json")
    row["registered"] = sfm["registered"]
    # For equal geometry, recover a missing branch before adding more frames of an already covered hall.
    parts = take_coverage(read_json(w / "frames.json"), sfm)
    weakest = min((p["placed"] / p["of"] for p in parts), default=1)
    return (-row["floors"], row.get("failed_checks", 1), row["largest_gap_m"], spread,
            -min(weakest, PLACED_PART_MIN), -row["registered"])


def check_map(args, w, scene, scale_cmd, frames_json, row):
    try:
        stage("scale", args, scene / "scale.json", scale_cmd)
    except SystemExit as exc:
        if exc.code != 3:
            raise
        row.update(exit=3, rejected=MAP_REJECTED[3])
        if not args.publish_anyway:
            for report in PATH_REPORTS.values():
                (w / report).unlink(missing_ok=True)
            return
        # Make this map usable if a later attempt fails and measure its path errors too.
        stage("scale", args, scene / "scale.json", [*scale_cmd, "--keep-anyway"])
    inspect_scaled(args, w, scene, frames_json, row)


def inspect_scaled(args, w, scene, frames_json, row):
    if read_json(scene / "scale.json").get("floors_disagree_pct"):
        row.update(exit=3, rejected=MAP_REJECTED[3])
    missing = set(args.floors) - {f["folder"] for f in read_json(scene / "alignment.json")["floors"]}
    if missing:
        row["missing_floors"] = sorted(missing)
        if not row["rejected"]:
            row.update(exit=6, rejected="missing floor footage in the map: " + ", ".join(sorted(missing)))
    failures = []
    try:
        check_paths(w, scene, frames_json, args.publish_anyway, failures)
    except SystemExit as exc:
        if exc.code not in (4, 8):
            raise
        if not row["rejected"]:
            row.update(exit=exc.code, rejected=MAP_REJECTED[exc.code])
        if not failures:
            failures.append(exc.code)
        if row["exit"] not in (4, 8) or len(failures) > 1:
            row["path_problem"] = ". ".join(MAP_REJECTED[code] for code in failures)
    if gaps := placement_problems(w, coverage_only=True):
        row["coverage"] = gaps
        if not row["rejected"]:
            row.update(exit=6, rejected=gaps[0])
    if row["rejected"]:
        row["failed_checks"] = len(failures) + (row["exit"] == 3) + bool(missing)


def recheck_map(args, w, scene, frames_json, current):
    """A partial report must never turn into a clean verdict or a lost fallback."""
    missing = set(args.floors) - {f.get("folder") for f in read_json(scene / "alignment.json")["floors"]}
    complete = all(map_json_ok(w / name, PATH_FIELDS[tool]) for tool, name in PATH_REPORTS.items())
    if (complete and current.get("missing_floors", []) == sorted(missing)
            and current.get("coverage", []) == placement_problems(w, coverage_only=True) and not current.get("warnings")):
        return
    log(f"Rechecking the scaled map from attempt {current['attempt']}.")
    new = {"attempt": current["attempt"], "how": how(current["attempt"]), "rejected": None}
    start = len(NOTES)
    inspect_scaled(args, w, scene, frames_json, new)
    if len(NOTES) > start:
        new["warnings"] = NOTES[start:]
        del NOTES[start:]
    for key in ("selected", "time_limited", "stopped_at_limit"):
        if key in current:
            new[key] = current[key]
    if new["rejected"]:
        fallback_rank(w, new)
    current.clear()
    current.update(new)
    map_reports(w, current)


def map_until_clean(args, w, sfm_cmd, align_cmd, scale_cmd, frames_json):
    """Stop at the first clean map. Fresh matches worked on 3 of 6 hostel runs vs 1 of 4 remaps."""
    scene = w / "sfm" / "scene"
    rematch = [c for c in sfm_cmd if c != "--reuse-matches"]
    history = w / "map_attempts.json"
    cached = (not forced(args, "scale") and map_json_ok(scene / "scale.json")
              and map_json_ok(scene / "alignment.json", ("floors",)))
    tries = previous_attempts(w) if cached else []

    def save():
        temp = history.with_suffix(".tmp")
        write_json(temp, tries)
        temp.replace(history)

    best = None
    if tries:
        current = chosen_map(tries)
        recheck_map(args, w, scene, frames_json, current)
        save()
        if not current["rejected"] or len(tries) >= args.map_tries or tries[-1].get("stopped_at_limit", 0) >= args.map_tries:
            if current["rejected"] and not args.publish_anyway:
                raise SystemExit(current["exit"])
            log(f"Reusing mapping attempt {current['attempt']} and its path checks.")
            NOTES.extend(current.get("warnings", []))
            return tries
        elif args.publish_anyway:
            best = current
            rank = fallback_rank(w, best)
            best["selected"] = True
            map_reports(w, best)
            save()
    else:
        history.unlink(missing_ok=True)
        # Never pair a new attempt's reports with an older parked scene.
        stored = w / "map_attempts"
        if any(stored.glob("*/saved/scene")):
            stored.rename(w / f"interrupted_maps_{time.time_ns()}")

    start = len(NOTES)
    previous_minutes = read_json(w / "sfm" / "sfm_report.json").get("minutes", 0) if best else 0
    for attempt in range(len(tries) + 1, args.map_tries + 1):
        started = time.monotonic()
        if best and not retry_fits(args, previous_minutes, started):
            best["time_limited"] = True
            tries[-1]["stopped_at_limit"] = args.map_tries
            break
        row = {"attempt": attempt, "how": how(attempt), "rejected": None}
        active = args
        if best:
            move_map(w, best)
            active = copy(args)
            active.retrying_map = True
        try:
            if attempt > 1:
                log("Matching and mapping again.")
                args.ran = active.ran = True
            stage("sfm", active, w / "sfm" / "sfm_report.json", sfm_cmd if attempt == 1 else rematch)
            stage("align", active, scene / "alignment.json", align_cmd)
            check_map(active, w, scene, scale_cmd, frames_json, row)
            previous_minutes = max(previous_minutes, (time.monotonic() - started) / 60,
                                   read_json(w / "sfm" / "sfm_report.json").get("minutes", 0))
        except SystemExit as exc:
            if exc.code == NO_GEOMETRY:
                row.update(exit=NO_GEOMETRY, failed=True, rejected="no usable reconstruction. See pipeline.log.")
                tries.append(row)
                save()
                log(f"Attempt {attempt} found no usable geometry.")
                continue
            if not best:
                raise
            row.update(exit=exc.code, failed=True, stopped_at_limit=args.map_tries,
                       rejected=f"mapping failed (exit {exc.code}). See pipeline.log.")
            tries.append(row)
            log(f"Attempt {attempt} failed (exit {exc.code}). Keeping the saved map.")
            break
        tries.append(row)
        if len(NOTES) > start:
            row["warnings"] = NOTES[start:]
            del NOTES[start:]
        if row["rejected"]:
            map_reports(w, row)
            log(f"Mapping attempt {attempt} rejected: {row['rejected']}.")
            if not args.publish_anyway:
                save()
                continue
            candidate = fallback_rank(w, row)
            if best and candidate >= rank:
                save()
                continue
            rank = candidate
            row["selected"] = True
        if best:
            best.pop("selected", None)
        save()
        if best:
            remove(w / "map_attempts" / str(best["attempt"]) / "saved")
        if not row["rejected"]:
            NOTES.extend(row.get("warnings", []))
            return tries
        best = row
    if not best:
        raise SystemExit(tries[-1]["exit"])
    move_map(w, best, restore=True)
    del NOTES[start:]
    NOTES.extend(best.get("warnings", []))
    save()
    log(f"No clean map. Building from attempt {best['attempt']} of {len(tries)}.")
    return tries


def used_lighter_settings(out, args):
    try:
        return read_json(out / "config.json")["data_factor"] == args.data_factor * 2
    except (OSError, ValueError, KeyError):
        return False


def train_floor(args, scene, train_args):
    out = scene.parent / "train"
    model = out / "point_cloud.ply"
    if model.exists():
        return
    reduced = used_lighter_settings(out, args)
    for small in ([True] if reduced else [False, True]):
        cmd = [PY, HERE / "train.py", "--scene", scene, "--out", out, *(lighter(train_args) if small else train_args)]
        if (out / "checkpoint.pt").exists():
            cmd += ["--resume", out / "checkpoint.pt"]
        else:
            (out / "train_log.csv").unlink(missing_ok=True)
        try:
            run(cmd, args.work / "pipeline.log")
            return
        except SystemExit:
            if not args.publish_anyway:
                raise
            # train.py replaces the PLY atomically before scoring. Preserve it if only evaluation failed.
            if model.exists():
                log(f"{scene.parent.name}: scoring failed after export. Keeping the trained model.")
                return
            if small:
                raise
            log(f"Training {scene.parent.name} failed. Retrying with half the Gaussians and half-size images.")
            remove(out)


def train_floors(args, w, train_args):
    """One Gaussian model per floor (each with the stairs that touch it), merged for the walkable map."""
    merged = w / "train" / "point_cloud.ply"
    if merged.exists() and (merged.parent / "metrics.json").exists() and not forced(args, "train"):
        log(f"train: already done ({merged})")
        return
    if forced(args, "train"):
        for d in [w / "train", *storey_dirs(w)]:
            remove(d)
    resume_from(args, "nav")  # training resumes per floor, navigation needs the new merge
    args.ran = True
    t = time.time()
    log("=== train (one model per floor) ===")
    run([PY, HERE / "storeys.py", "split", "--run", w], w / "pipeline.log")
    for scene in storey_dirs(w, "scene"):
        s = time.time()
        train_floor(args, scene, train_args)
        MINUTES[f"train {scene.parent.name}"] = (time.time() - s) / 60
    run([PY, HERE / "storeys.py", "merge", "--run", w], w / "pipeline.log")
    try:
        run([PY, HERE / "storeys.py", "eval", "--run", w], w / "pipeline.log")
    except SystemExit:
        # Only a score of the merged model; the scene is already complete, so the build goes on.
        log("Could not score the merged model on the held-out views; continuing without that score.")
    MINUTES["train"] = (time.time() - t) / 60
    log(f"train took {MINUTES['train']:.1f} min")


NOTES = []     # problems for report.json that do not stop publishing


def lighter(train_args):
    a = list(train_args)
    i, j = a.index("--cap-max") + 1, a.index("--data-factor") + 1
    a[i], a[j] = max(4, a[i] // 2), a[j] * 2
    return a


def storey_dirs(w, sub=""):
    dirs = [p for p in w.glob("storey*") if p.is_dir() and re.fullmatch(r"storey-?\d+", p.name)]
    return [d / sub for d in sorted(dirs, key=lambda p: int(p.name[6:])) if (d / sub).exists()]


def walkcheck(scene_dir, out):
    """The viewer's own collision code walks the exported map from the spawn point."""
    node = shutil.which("node")
    if not node:
        raise SystemExit("node is needed for the walkcheck")
    subprocess.run([node, str(HERE / "walkcheck.mjs"), str(scene_dir), str(out)], check=True,
                   stdout=subprocess.DEVNULL)
    return read_json(out)


def check_export(args, staged):
    """A failed diagnostic rejects a strict build. A hand-over build records it and publishes."""
    w = args.work
    problems = []
    walk, checks = None, []
    try:
        (w / "walkcheck.json").unlink(missing_ok=True)
        walk = walkcheck(staged, w / "walkcheck.json")
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, SystemExit) as exc:
        problems.append(f"walkcheck could not finish ({exc})")
    try:
        (w / "checks.json").unlink(missing_ok=True)
        run([PY, HERE / "checks.py", "--run", w, "--measurements", args.measurements.resolve()], w / "pipeline.log")
        checks = read_json(w / "checks.json")["checks"]
    except (OSError, ValueError, KeyError, SystemExit) as exc:
        problems.append(f"Could not check the model against the tape ({exc}). See pipeline.log.")
    return walk or {}, checks, problems + acceptance_problems(walk, checks)


def survey_places(args, work, poses, published):
    try:
        from places import publish_roster
        problems = publish_roster(published, args.measurements)
    except (Exception, SystemExit) as exc:
        problems = [f"Could not publish survey place names ({exc})"]
    try:
        from markers import locate_markers
        markers = locate_markers(published, poses, work / "frames.json", args.measurements)
    except (Exception, SystemExit) as exc:
        markers = {"problems": [f"Could not locate markers ({exc})"]}
    return markers, [*problems, *markers["problems"]]


def hardware():
    gpu = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                         capture_output=True, text=True).stdout.strip() if shutil.which("nvidia-smi") else "none"
    return {"gpu": gpu, "cpu": platform.processor() or platform.machine(), "python": platform.python_version()}


def fmt(t):
    return f"{int(t // 60)}:{t % 60:04.1f}"


def path_details(work):
    """Report only the selected map, including when a better earlier attempt was restored."""
    path = work / PATH_REPORTS["foldcheck"]
    if not path.is_file():
        return []
    try:
        return [f"{p['video']} {fmt(p['from_s'])}-{fmt(p['to_s'])}: "
                f"mapped positions are {p['metres']} m apart ({p['kind']}). Check this stretch against the video."
                for p in read_json(path)["problems"]]
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return ["Could not read camera jump times. Check pipeline.log."]


def spans(names, by_name):
    """Frame names -> [clip, start, end] stretches, splitting where frames are more than 3 s apart."""
    out, cur = [], None
    for clip, t in sorted((by_name[n]["clip"], by_name[n]["time"]) for n in names if n in by_name):
        if cur and cur[0] == clip and t - cur[2] <= 3.0:
            cur[2] = t
        else:
            if cur:
                out.append(cur)
            cur = [clip, t, t]
    return out + [cur] if cur else out


def level_names(survey):
    """Use the crew's names even during a partial check with an unfinished survey."""
    from folders import floor_number
    names = {}
    labels = survey.get("floor_names") if isinstance(survey, dict) else None
    if isinstance(labels, dict):
        for code, name in labels.items():
            try:
                if isinstance(name, str) and name.strip():
                    names[floor_number(code)] = name.strip()
            except (AttributeError, SystemExit):
                continue
    return names


def walk_label(folder, names):
    from folders import parse, staircase
    kind = parse(folder)
    def level(n):
        return names.get(n) or (f"Basement {1 - n}" if n <= 0 else "Ground floor" if n == 1 else f"Floor {n - 1}")
    if kind[0] == "floor":
        return level(kind[1])
    return f"Stairs {staircase(folder)[0]}, {level(kind[1])} to {level(kind[2])}"


def shape_report(work, folders, floor_to_floor, labels):
    """Placed is not the same as right: a dark stairwell can be placed at the wrong height. Each stairs
    video must start and end at the camera height of the floors it joins, next to that floor's own
    frames, and the floors must be as far apart as measured. Returns the number of problems."""
    import numpy as np
    import pycolmap
    from folders import parse
    rec = pycolmap.Reconstruction(work / "sfm" / "scene" / "sparse")
    centre = {im.name: im.projection_center() for im in rec.images.values() if im.has_pose}
    plane, floor_xz = {}, {}
    for folder, names in folders.items():
        kind = parse(folder)
        pts = np.array([centre[n] for n in names if n in centre])
        if kind[0] == "floor" and len(pts):
            plane[kind[1]] = float(np.median(pts[:, 1]))
            floor_xz[kind[1]] = pts[:, [0, 2]]
    problems = 0
    for folder, names in folders.items():
        kind = parse(folder)
        if kind[0] != "stairs" or kind[1] not in plane or kind[2] not in plane:
            continue
        placed = [n for n in sorted(names) if n in centre]
        for end, floor, part in (("start", kind[1], placed[:8]), ("end", kind[2], placed[-8:])):
            if not part:
                continue
            p = np.median(np.array([centre[n] for n in part]), axis=0)
            dy = p[1] - plane[floor]
            dxz = float(np.min(np.linalg.norm(floor_xz[floor] - p[[0, 2]], axis=1)))
            bad = abs(dy) > 0.3 or dxz > 1.5
            print(f"{'!' if bad else ' '} {walk_label(folder, labels)} {end}: {dy:+.2f} m from the level walk's "
                  f"camera height, {dxz:.1f} m from its nearest frame.")
            problems += bad
    if floor_to_floor and len(plane) >= 2:
        k = sorted(plane)
        for a, b in zip(k, k[1:]):
            got = plane[b] - plane[a]
            bad = abs(got / floor_to_floor - 1) > 0.10
            start, end = (walk_label(f"floor{n}", labels) for n in (a, b))
            print(f"{'!' if bad else ' '} {start} to {end}: {got:.2f} m in the model against {floor_to_floor:.2f} m "
                  f"measured ({100 * (got / floor_to_floor - 1):+.0f}%)")
            problems += bad
    return problems


def check_report(work, floor_to_floor=None, survey=None):
    frames = read_json(work / "frames.json")
    sfm = read_json(work / "sfm" / "sfm_report.json")
    labels = level_names(survey)
    by_name = {f["name"]: f for f in frames["frames"]}
    others = sfm["other_pieces"]
    elsewhere = {n for piece in others for n in piece}
    def where(clip, a, b):
        return f"clip {clip} {fmt(a)}-{fmt(b)}"
    print("\n================ ON-SITE CHECK ================")
    print(f"Placed {sfm['registered']} of {sfm['images']} frames ({100 * sfm['registered_fraction']:.0f}%) in the main model.")
    problems = len(sfm.get("problems", []))
    for problem in sfm.get("problems", []):
        print(f"! {problem}")
    folders = {}
    for f in frames["frames"]:
        if f.get("folder"):
            folders.setdefault(f["folder"], []).append(f["name"])
    lost = set(sfm["unregistered"])
    for folder, names in folders.items():   # each part of the walk must be placed on its own merits
        placed = sum(n not in lost for n in names)
        flag = "!" if placed < PLACED_MIN * len(names) else " "
        print(f"{flag} {walk_label(folder, labels)}: placed {placed} of {len(names)} frames")
        problems += flag == "!"
    for row in take_coverage(frames, sfm):
        flag = "!" if row["placed"] < PLACED_PART_MIN * row["of"] else " "
        print(f"{flag} {row['take']}: placed {row['placed']} of {row['of']} frames")
        problems += flag == "!"
    if sfm["models"] > 1:
        print(f"! The capture broke into {sfm['models']} pieces that do not connect.")
        problems += 1
    for i, piece in enumerate(others, 2):
        parts = ", ".join(where(c, a, b) for c, a, b in spans(piece, by_name))
        print(f"! Piece {i} ({len(piece)} frames: {parts}) is not joined to the main model. "
              f"Capture a slow, overlapping join from it into an area of the main model.")
    for clip, a, b in spans([n for n in sfm["unregistered"] if n not in elsewhere], by_name):
        if b - a >= 1.0:
            print(f"! {where(clip, a, b)}: missing from the quick map.")
            problems += 1
    for clip, a, b in frames["blurry_spans"]:
        print(f"! {where(clip, a, b)}: blurry.")
        problems += 1
    if folders and (work / "sfm" / "scene" / "alignment.json").exists():
        problems += shape_report(work, folders, floor_to_floor, labels)
    if (work / "sfm" / "scene" / "alignment.json").exists():
        from foldcheck import check
        for p in check(work / "sfm" / "scene", work / "frames.json")[1]:
            print(f"! {where(p['clip'], p['from_s'], p['to_s'])}: the camera path jumps {p['metres']} m.")
            problems += 1
        from staircheck import check as stair_joins, describe
        for join in stair_joins(work / "sfm" / "scene", work / "frames.json", floor_to_floor):
            apart = join["result"] == "apart"
            print(f"{'!' if apart else ' '} {describe(join)}.")
            problems += apart
    good = sfm["registered_fraction"] >= PLACED_MIN and sfm["models"] == 1 and not problems
    print("RESULT:", "Quick map passed. Check the doors and signs against your list." if good else
          "Review the flagged clips. Keep the originals. If permitted, repeat the missed stretch with overlap.")
    print("===============================================\n")
    return good


def main():
    MINUTES.clear()
    NOTES.clear()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("videos", nargs="+", type=Path, help="capture videos in filming order, or a folder of them")
    ap.add_argument("--id", required=True, help="short scene id, used in the viewer URL")
    ap.add_argument("--name", help="scene name shown in the viewer")
    ap.add_argument("--work", type=Path, help="working folder (default work/runs/<id>)")
    ap.add_argument("--check", action="store_true", help="quick on-site check only")
    ap.add_argument("--redo", choices=STAGES, help="rerun this stage and the ones after it")
    ap.add_argument("--fps", type=float, default=6.0, help="frames per second of video used for camera poses")
    ap.add_argument("--dense", action="append", metavar="VIDEO=START-END@FPS",
                    help="a stretch of one video sampled at a higher rate (see frames.py); repeatable")
    ap.add_argument("--steps", type=int, default=30000)
    ap.add_argument("--schedule-steps", type=int, default=30000,
                    help="training schedule length for a fresh run. Keep fixed when resuming")
    ap.add_argument("--camera-groups", help="one lens number per source video in input order. "
                    "Use 1,1,2 for two clips from one lens and a third from another. Default: one lens")
    ap.add_argument("--train-every", type=int,
                    help="keep every Nth registered image before validation holdout. Default targets 3 fps")
    ap.add_argument("--max-spz-mb", type=int, default=80, help="size budget per storey for web export in decimal MB")
    ap.add_argument("--cap-max", type=int, default=1500000, help="Gaussian budget (1.5M for 24 GB, 400k for 6 GB)")
    ap.add_argument("--train-max", type=int, default=0,
                    help="most frames kept for training across all floors (default 0: no cap, every frame at the "
                         "training rate). Training holds the floor's frames in RAM (about 8 MB each at 1080p) and "
                         "stops at the start if they do not fit; then thin them with this or use --data-factor")
    ap.add_argument("--data-factor", type=int, default=1, help="training image downscale")
    ap.add_argument("--patch-size", type=int, help="training crop size; 0 forces full images (default: crops only on <=8 GB GPUs)")
    ap.add_argument("--reuse-matches", action="store_true", help="when camera poses run again (--redo sfm), keep the saved "
                    "features and matches and only map again. Mapping is not repeatable, so this can turn out differently")
    ap.add_argument("--grid", action=argparse.BooleanOptionalAction, default=True,
                    help="correct brightness and colour differences between frames during training (default on). "
                         "Without it, a stretch filmed twice at different exposures comes out smeared")
    ap.add_argument("--map-tries", type=int, default=3, help="total mapping attempts for coverage, geometry or scale problems (default 3)")
    ap.add_argument("--budget-minutes", type=float, help="time available when processing starts. Avoid rematching a usable "
                    "map if it would consume the estimated training and export time. This does not stop a running stage.")
    ap.add_argument("--publish-anyway", action="store_true", help="train and publish even when too few frames "
                    "were placed or the finished scene fails its checks (report.json still lists the problems)")
    ap.add_argument("--map-every", type=int, help="map every Nth frame, then place the rest (default 1, and 4 for --check)")
    ap.add_argument("--floor-to-floor", type=float, help="measured height between floors (m); --check compares the model with it")
    ap.add_argument("--measurements", type=Path, help="taped survey (measurements.json): floor-to-floor heights, floor "
                                                      "names and, for a single floor, the camera height")
    ap.add_argument("--plan", type=Path, help="optional floor plan used to place named destinations after export")
    ap.add_argument("--names", type=Path, help="organizer place names for capture marks and video detection, one per line")
    ap.add_argument("--detect-places", action="store_true", help="suggest places from mapped frames (objects and "
                    "sign text) for review in the place editor; worth it where the venue has readable signs")
    ap.add_argument("--people", action=argparse.BooleanOptionalAction,
                    help="mask people during matching and training. Off unless --people or people_present is true in the survey")
    args = ap.parse_args()
    args.started = time.monotonic()
    if args.budget_minutes is not None and (not math.isfinite(args.budget_minutes) or args.budget_minutes <= 0):
        ap.error("--budget-minutes must be positive")
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+", args.id) or args.id.lower() in (".", "..", "index.json"):
        ap.error("--id must be a scene name using letters, digits, underscores, dots or hyphens")
    if not math.isfinite(args.fps) or args.fps <= 0 or args.map_tries < 1 or args.map_every is not None and args.map_every < 1:
        ap.error("--fps, --map-tries and --map-every must be positive")
    if args.schedule_steps < 1 or args.max_spz_mb < 1 or (args.train_every is not None and args.train_every < 1):
        ap.error("--schedule-steps, --max-spz-mb and --train-every must be positive")
    if args.steps < 1 or args.cap_max < 4 or args.data_factor < 1 or args.train_max < 0 or (args.patch_size or 0) < 0:
        ap.error("training needs positive steps and data factor, at least four Gaussians and nonnegative frame and patch limits")
    if args.floor_to_floor is not None and (not math.isfinite(args.floor_to_floor) or args.floor_to_floor <= 0):
        ap.error("--floor-to-floor must be a positive height in metres")
    from folders import sections
    from camera_groups import parse as parse_groups
    try:
        named = {Path(p): sections(Path(p)) for p, _ in video_inputs(args.videos)}
        args.camera_groups = parse_groups(args.camera_groups, len(named))
    except (ValueError, OSError) as exc:
        ap.error(str(exc))
    if unnamed := [p.name for p, rows in named.items() if not rows[0][2]]:
        ap.error("name every video R<nn>_<floor>_<Room> or R<nn>_Stairs[letter]_<from>-<to>, with <from> and <to> "
                 f"adjacent floors: {', '.join(unnamed)}")
    args.sections = [[str(p), *map(list, rows)] for p, rows in named.items() if len(rows) > 1]
    args.floors = sorted({f for rows in named.values() for _, _, f in rows if f.startswith("floor")})
    if not args.floors:
        ap.error("no floor video found. Name a floor take R<nn>_<floor>_<Room>")
    survey = {}
    try:
        if not args.check:
            survey = check_survey(ap, args)
        elif args.measurements:
            survey = read_json(args.measurements)
    except (OSError, ValueError, AttributeError) as exc:
        if not args.check:
            ap.error(f"cannot read the taped survey ({exc})")
        log(f"Checking without the unfinished survey ({exc}).")
    if args.people is None:
        args.people = survey.get("people_present") is True
    args.ran = False
    args.work = args.work or WORK / "runs" / (args.id + ("_check" if args.check else ""))
    args.work.mkdir(parents=True, exist_ok=True)
    w = args.work
    t0 = time.time()

    images = w / "frames"
    # The check samples as densely as the full run, at half the resolution, so it finds the same breaks.
    width = 960 if args.check else 1920
    old = w / "frames.json"
    args.map_every = args.map_every or (4 if args.check else 1)
    configure_resume(args, named, width, survey)
    dense = [x for d in args.dense or [] for x in ("--dense", d)]
    stage("frames", args, old, ["frames", *args.videos, "--out", images, "--fps", args.fps, "--width", width, *dense])
    if not args.check:
        once, worst = expected_minutes(old, args.map_tries)
        log(f"Fresh build estimate on an H100 with 12 CPU cores: {once / 60:.1f} h for one attempt, "
            f"{worst / 60:.1f} h for {args.map_tries} mapping attempts. "
            "Based on hostel defaults, excluding optional stages and training retries.")
    sfm_cmd = ["sfm", "--images", images, "--work", w / "sfm", "--map-every", args.map_every, "--frames-json", old]
    if args.camera_groups:
        sfm_cmd += ["--camera-groups", ",".join(map(str, args.camera_groups))]
    sfm_cmd += (["--max-features", 4096] if args.check else
                ["--train-every", args.train_every or max(1, round(args.fps / TRAIN_FPS)), "--train-max", args.train_max])
    sfm_cmd += ["--reuse-matches"] if args.reuse_matches else []
    sfm_report = w / "sfm" / "sfm_report.json"
    if not args.check and not forced(args, "sfm"):
        recover_map(w)
    if sfm_report.exists() and not forced(args, "sfm") and not complete_map(w):
        log("The cached reconstruction is incomplete. Rebuilding it from the frames.")
        args.redo = "sfm"
    mask_warning = None
    masking = {"status": "off"}
    if not args.people:
        log("Skipping people masking. Use --people if anyone is visible in the recordings.")
    if args.people:
        masks = w / "masks"
        mask_report = masks / "people.json"
        # New masks cannot affect a cached map. Retry detection when remapping.
        if forced(args, "sfm") or not sfm_report.exists():
            log("=== people (person masks) ===")
            mask_report.unlink(missing_ok=True)
            started = time.monotonic()
            try:
                run([PY, HERE / "people.py", "detect", "--images", images, "--out", masks], w / "pipeline.log")
            except SystemExit:
                mask_report.unlink(missing_ok=True)
            MINUTES["sfm masks"] = (time.monotonic() - started) / 60
            log(f"People masking took {MINUTES['sfm masks']:.1f} min")
        try:
            detected = read_json(mask_report)
            count = detected["frames_with_people"]
            masking = {"status": "applied" if count else "none detected",
                       "frames": detected["frames"], "frames_with_people": count,
                       "mean_masked_fraction": detected.get("mean_masked_fraction"),
                       "over_half_masked": len(detected.get("mostly_masked", []))}
            if count:
                sfm_cmd += ["--masks", masks]
            log(f"People masking: {count} of {detected['frames']} frames flagged, "
                f"{masking['over_half_masked']} more than half covered.")
        except (OSError, ValueError, KeyError, TypeError):
            masking = {"status": "unavailable"}
            mask_warning = "People masking unavailable. Anyone filmed may appear in the model. Use --redo sfm to retry."
            log(f"! {mask_warning}")
    scene = w / "sfm" / "scene"
    # Until the survey sets the scale, poses need only be roughly metric.
    align_cmd = ["align", "--scene", scene, "--camera-height", PROVISIONAL_HEIGHT, "--frames-json", old,
                 "--levels-from-cameras"]
    if args.measurements and "stepped_floor" in survey:
        align_cmd += ["--measurements", args.measurements.resolve()]
    if args.check:
        stage("sfm", args, sfm_report, sfm_cmd)
        stage("align", args, scene / "alignment.json", align_cmd)
        if not check_report(w, args.floor_to_floor, survey):
            raise SystemExit(5)
        return
    train_args = ["--steps", args.steps, "--cap-max", args.cap_max, "--data-factor", args.data_factor, "--lpips", "off"]
    if args.schedule_steps != 30000:
        train_args += ["--schedule-steps", args.schedule_steps]
    if args.patch_size is not None:
        train_args += ["--patch-size", args.patch_size]
    if args.grid:
        train_args.append("--grid")
    train = w / "train"
    scale_cmd = ["scale", "--scene", scene, "--frames-json", old, "--measurements", args.measurements.resolve()]
    attempts = map_until_clean(args, w, sfm_cmd, align_cmd, scale_cmd, old)
    if mask_warning:
        NOTES.append(mask_warning)
    if (w / "arcore_check.json").exists():
        for take in read_json(w / "arcore_check.json")["takes"]:
            if "skip_reason" in take:
                NOTES.append(f"{take['video']}: ignored phone positions ({take['skip_reason']}).")
    if problems := placement_problems(w):
        for p in problems:
            log(f"! {p}")
        if not args.publish_anyway:
            log("Stopping before training. Run with --check to see which parts to film again, or add "
                "--publish-anyway to build what was placed.")
            raise SystemExit(6)
    train_floors(args, w, train_args)
    splats = ["--storey-splats", *[d / "point_cloud.ply" for d in storey_dirs(w, "train")]]
    stage("nav", args, w / "nav" / "nav.json",
          ["nav", "--splats", train / "point_cloud.ply", "--scene", scene, "--out", w / "nav"])
    # Export into the run folder; the viewer gets the scene only after it passes the checks below.
    staged = w / "stage" / "public" / "scenes" / args.id
    stage("export", args, staged / "manifest.json",
          ["export", *splats, "--scene", scene, "--nav", w / "nav", "--id", args.id, "--name", args.name or args.id,
           "--viewer", w / "stage", "--max-spz-mb", args.max_spz_mb])

    walk, checks, rejected = check_export(args, staged)
    sfm = read_json(w / "sfm" / "sfm_report.json")
    rejected.extend(placement_problems(w))
    mapped = chosen_map(attempts)
    source = f"Built from mapping attempt {mapped['attempt']} of {len(attempts)}."
    if attempts[-1].get("failed"):
        rejected.append(f"Mapping attempt {len(attempts)} failed (exit {attempts[-1]['exit']}). See pipeline.log.")
    path_problem = mapped.get("path_problem")
    if mapped.get("time_limited"):
        NOTES.append(f"Skipped another mapping attempt to reserve time for training and export. {source}")
    if mapped.get("missing_floors"):
        rejected.append(f"Missing from this scene: {', '.join(mapped['missing_floors'])}. {source}")
    if not path_problem and mapped.get("exit") in (4, 8):
        path_problem = MAP_REJECTED[mapped["exit"]]
    if path_problem:
        rejected.append(f"{path_problem}. {source}")
        rejected.extend(path_details(w))
    if spread := read_json(scene / "scale.json").get("floors_disagree_pct"):
        rejected.append(f"the floors came out at different sizes (camera heights differ by {spread}%). {source}")
    scores = read_json(train / "metrics.json")["storeys"]
    for k, result in scores.items():
        if used_lighter_settings(w / f"storey{k}" / "train", args):
            rejected.append(f"storey{k}: training failed and ran again with half the Gaussians and half-size images")
        if not result["neutral"]:
            NOTES.append(f"storey{k}: held-out scoring failed after training. Kept the trained model.")
        elif "merged_neutral_psnr" not in result:
            NOTES.append(f"storey{k}: the merged model was not scored on the held-out views.")
    detection = suggest_places(args, w, scene, staged)
    report = {
        "command": " ".join(sys.argv),
        "inputs": [{"file": Path(p).name, "bytes": n} for p, n in video_inputs(args.videos)],
        "hardware": hardware(),
        "minutes": {k: round(v, 1) for k, v in MINUTES.items()},
        "frames_placed": {"placed": sfm["registered"], "of": sfm["images"]},
        "frames_by_take": take_coverage(read_json(old), sfm),
        "map_attempts": attempts,
        "people_masking": masking,
        "selected_map_attempt": mapped["attempt"],
        "budget_minutes": args.budget_minutes,
        "scale": read_json(scene / "scale.json"),
        "scale_error": checks,
        "held_out": {f"storey{k}": r["neutral"] for k, r in scores.items()},
        "walkcheck": {f["name"]: {k: f[k] for k in ("walkable_m2", "body_fits_m2", "walker_reach_m2")}
                      for f in walk.get("floors", [])},
        "walkcheck_stuck_on_floors_m2": walk.get("stuck_on_floors_m2"),
        "filmed_path_reached": walk.get("filmed_path"),
        "place_detection": detection,
        "problems": [*rejected, *NOTES, *detection["problems"]],
        "published": False,
    }
    write_json(w / "report.json", report)
    for f, r in report["walkcheck"].items():
        log(f"walkcheck {f}: walker reaches {r['walker_reach_m2']} m2 of {r['walkable_m2']} m2 walkable")
    log(f"Report: {w / 'report.json'}")
    if rejected and not args.publish_anyway:
        for p in rejected:
            log(f"! {p}")
        log(f"Not published: the scene failed the checks above. It is in {staged}; --publish-anyway publishes it.")
        raise SystemExit(7)
    published = REPO / "viewer" / "public" / "scenes" / args.id
    previous = publish(staged, published, args.id, args.name or args.id, w)
    if previous:
        report["problems"].append(f"The walkable map changed. Old places are in {previous.name}. Check the new entrances.")
    write_json(staged.parent / "index.json", [{"id": args.id, "name": args.name or args.id}])
    report["published"] = True
    report["markers"], survey_problems = survey_places(args, w, scene, published)
    report["problems"].extend(survey_problems)
    marks, plan_problems = capture_places(args, w, scene, staged, published)
    report["place_marks"] = marks
    report["problems"].extend([*marks["problems"], *plan_problems, *publish_suggestions(staged, published)])
    try:
        write_json(w / "report.json", report)
    except OSError as exc:
        log(f"! Could not update report.json: {exc}")
    if report["problems"]:
        log("Exported with warnings. Review these before using the scene:")
        for p in report["problems"]:
            log(f"! {p}")
    else:
        log("Exported without warnings. Verify the entrances and routes in the viewer.")
    log(f"Done in {(time.time() - t0) / 60:.0f} min. Open the viewer with ?scene={args.id}")

if __name__ == "__main__":
    main()
