"""Check capture-app takes before leaving the venue: is each video whole, did the phone keep tracking, does
the pose log cover the video, and does the walk have the right shape? Draws each take's path from above.

    python pipeline/takecheck.py captures/            # every <take>.mp4 with its <take>_poses.csv
    python pipeline/takecheck.py captures/ --tape R01_FF_Corridor=12.4   # walked metres to compare, per take

Writes takecheck.json and <take>_path.png. Exit 1 if a take needs attention before leaving.
"""
import argparse
import csv
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

import folders
from arcore import MAX_SPEED, poses_csv, read_poses, tracking_jumps
from common import capture_files, ffmpeg
from video_probe import probe as camera_track

MIN_TRACKED = 0.90   # of the take's pose rows
MAX_SPAN_GAP = 1.0   # s between the pose log's span and the video's duration
END_HOLD = 3.0       # s standing still at each endpoint in the field SOP
TAPE_TOLERANCE = 0.03
MIN_STAIRS_RISE = 1.5       # m: one flight between floors is about 3 m
MAX_STAIRS_OVERSHOOT = 1.0  # m past the end height: more is going up and coming back


def probe(video):
    try:
        info = camera_track(video)
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError):
        return None
    info["duration_s"] = info.pop("duration")
    info["fps"] = round(info["fps"], 2)
    return info


def read_all(path):
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    ns = np.array([int(r["timestamp_ns"]) for r in rows], dtype=np.int64)
    if len(ns) and (ns[0] <= 0 or (ns[1:] <= ns[:-1]).any()):
        raise ValueError("pose timestamps must be positive and strictly increasing")
    ok = np.array([r["tracking_state"] == "TRACKING" for r in rows], bool)
    c = np.array([[float(r[k]) for k in ("tx", "ty", "tz")] for r in rows]).reshape(-1, 3)
    q = np.array([[float(r[k]) for k in ("qx", "qy", "qz", "qw")] for r in rows if r["tracking_state"] == "TRACKING"])
    if not np.isfinite(c).all() or (len(q) and not np.allclose(np.linalg.norm(q, axis=1), 1, atol=0.01)):
        raise ValueError("invalid pose coordinates or rotation")
    reasons = {}
    for r in rows:
        if r["tracking_state"] != "TRACKING":
            reasons[r["failure_reason"]] = reasons.get(r["failure_reason"], 0) + 1
    raw = None
    if rows and "raw_tx" in rows[0]:
        raw = np.array([[float(r[k]) for k in ("raw_tx", "raw_ty", "raw_tz")] for r in rows])
    return ns, ok, c, reasons, raw


def check_sidecars(video, ns, ok, take, problems):
    meta = video.with_name(video.stem + "_meta.json")
    marks = video.with_name(video.stem + "_marks.csv")
    count = 0
    if marks.exists():
        previous = 0
        with marks.open(newline="", encoding="utf-8") as f:
            for count, row in enumerate(csv.DictReader(f), 1):
                stamp = int(row["timestamp_ns"])
                i = np.searchsorted(ns, stamp)
                if (int(row["mark_number"]) != count or stamp <= previous
                        or i == len(ns) or ns[i] != stamp or not ok[i]):
                    problems.append(f"{marks.name} row {count + 1}: check mark order and tracked frame timestamp")
                previous = stamp
        if not count:
            problems.append(f"{marks.name} is empty")
    take["marks"] = count
    if meta.exists():
        data = json.loads(meta.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"invalid {meta.name}")
        if data.get("take") != video.stem or data.get("status") != "saved" or data.get("stop_reason") != "user_stop":
            problems.append(f"{meta.name}: check take name and recording end ({data.get('status')}, {data.get('stop_reason')})")
        if data.get("pose_rows") != len(ns):
            problems.append(f"{meta.name} says {data.get('pose_rows')} pose rows, found {len(ns)}")
        if data.get("mark_count", 0) != count:
            problems.append(f"{meta.name} says {data.get('mark_count')} marks, found {count} in {marks.name}")


def draw(path_png, c, ok):
    from PIL import Image, ImageDraw
    size, pad = 800, 30
    # Paused samples have no position. Bridge the gap in red between tracked points.
    indices = np.flatnonzero(ok)
    xz = c[ok][:, [0, 2]]
    lo, hi = xz.min(0), xz.max(0)
    span = max(float((hi - lo).max()), 1.0)
    px = lambda p: (pad + (p[0] - lo[0]) / span * (size - 2 * pad), pad + (p[1] - lo[1]) / span * (size - 2 * pad))
    im = Image.new("RGB", (size, size), "white")
    d = ImageDraw.Draw(im)
    for i in range(len(xz) - 1):
        consecutive = indices[i + 1] == indices[i] + 1
        d.line([px(xz[i]), px(xz[i + 1])], fill=(0, 140, 70) if consecutive else (220, 40, 40), width=3)
    d.ellipse([px(xz[0])[0] - 6, px(xz[0])[1] - 6, px(xz[0])[0] + 6, px(xz[0])[1] + 6], outline="blue", width=3)
    d.text((10, size - 20), f"{span:.1f} m across; green tracked, red lost, blue circle = start", fill="black")
    im.save(path_png)


def name_problem(stem):
    """The pipeline places a take by its name alone; a name it cannot place would be left out of the build."""
    try:
        folder = folders.video_folder(stem)
    except SystemExit as exc:
        return str(exc)
    if folder is None:
        return (f"the pipeline cannot place '{stem}': name floors R<nn>_<floor>_<Room> (R01_FF_Corridor) and "
                "stairs R<nn>_Stairs[letter]_<from>-<to> between adjacent floors (R03_Stairs_FF-SF or "
                "R05_StairsB_FF-SF), floor codes GF FF SF TF <n>F B<n>")
    return None


def duplicate_stairs(stems):
    """{stem: problem} for each later take of a staircase direction already filmed; the build keeps one."""
    first, out = {}, {}
    for s in stems:
        if name_problem(s):
            continue
        f = folders.video_folder(s)
        if f and f.startswith("stairs"):
            if f in first:
                out[s] = f"same staircase and direction as {first[f]}: keep one of the two takes"
            first.setdefault(f, s)
    return out


def stairs_problems(stem, heights):
    """A stairs take must climb (or descend) once, from the first floor in its name to the second: the pipeline
    gives its first half to the first floor and its second half to the second, so a take that goes up and comes
    back down would tie the lower floor's frames to the upper floor."""
    folder = folders.video_folder(stem)
    if not folder or len(heights) < 2:
        return []
    kind = folders.parse(folder)
    if kind[0] != "stairs":
        return []
    _, a, b = kind
    rise = float(heights[-1] - heights[0])
    up = b > a
    if abs(rise) < MIN_STAIRS_RISE:
        return [f"starts and ends {abs(rise):.1f} m apart in height: film each direction of the stairs as its own take"]
    if (rise > 0) != up:
        return [f"goes {'down' if rise < 0 else 'up'} {abs(rise):.1f} m but the name says {'up' if up else 'down'}: swap the floor codes"]
    overshoot = float((heights.max() - heights[-1]) if up else (heights[-1] - heights.min()))
    if overshoot > MAX_STAIRS_OVERSHOOT:
        return [f"turns back {overshoot:.1f} m before the end: film each direction of the stairs as its own take"]
    return []


def turn_sync(video, info):
    """Estimate lag on a short, stationary turn test only. Positive means the video turns later."""
    t, _, look = read_poses(poses_csv(video))
    cmd = [ffmpeg(), "-v", "error", "-threads", "2", "-i", str(video), "-map", f"0:{info['index']}",
           "-vf", "setpts=PTS-STARTPTS,fps=30,scale=160:90,format=gray", "-t", "20", "-f", "rawvideo", "-"]
    pixels = subprocess.run(cmd, check=True, stdout=subprocess.PIPE).stdout
    images = np.frombuffer(pixels, np.uint8).reshape(-1, 90 * 160)
    motion = np.abs(np.diff(images.astype(np.int16), axis=0)).mean(axis=1)
    if len(motion) < 120 or len(t) < 2 or np.max(np.linalg.norm(look - look[0], axis=1)) < 1:
        raise ValueError("record a clear quarter turn and return in the first 20 seconds")
    # Compare motion at 30 Hz, keeping one second of margin for shifts on either side.
    heading = np.unwrap(np.arctan2(look[:, 0], look[:, 2]))
    speed = np.abs(np.diff(np.interp(np.arange(len(images)) / 30, t, heading)))[30:-30]
    windows = np.lib.stride_tricks.sliding_window_view(motion, len(speed))
    with np.errstate(invalid="ignore", divide="ignore"):
        scores = np.corrcoef(speed, windows)[0, 1:]
    if not np.isfinite(scores).any() or np.nanmax(scores) < 0.6:
        raise ValueError("unclear turn timing: repeat in good light with textured doors in view")
    best = int(np.nanargmax(scores))
    return {"video_lag_s": round((best - 30) / 30, 3), "correlation": round(float(scores[best]), 3)}


def check(video, tape=None, *, stock=False, decode=False, sync=False):
    take = {"take": video.stem}
    problems = []
    info = probe(video)
    take["video"] = info
    try:
        parts = folders.sections(video)
    except (OSError, ValueError, csv.Error, SystemExit) as exc:
        return take | {"problems": [f"Check the section list: {exc}"]}
    if len(parts) == 1:
        if problem := name_problem(video.stem):
            problems.append(problem)
    else:
        take["sections"] = [name for _, name, _ in parts]
        for i, (start, name, _) in enumerate(parts):
            end = parts[i+1][0] if i+1 < len(parts) else (info or {}).get("duration_s", 0)
            if end - start < 2 * END_HOLD:
                problems.append(f"{name}: section shorter than 6 s or beyond the video. Check times.")
    if not info or info["duration_s"] <= 0:
        problems.append("the video is missing, empty or unreadable")
    elif info["duration_s"] < 2 * END_HOLD:
        problems.append("under 6 s: check for an accidental stop or a partial copy")
    if info and info["duration_s"] > 0 and decode:
        cmd = [ffmpeg(), "-v", "error", "-xerror", "-threads", "2", "-i", str(video),
               "-map", f"0:{info['index']}", "-enc_time_base", "1:1000000", "-f", "null", "-"]
        if subprocess.run(cmd).returncode:
            problems.append("decode failed: recopy the original and check playback")
    pcsv = poses_csv(video)
    if not pcsv.exists():
        if stock and not any(video.with_name(video.stem + s).exists() for s in ("_meta.json", "_marks.csv")):
            take["stock"] = True
            if tape is not None or sync:
                problems.append("cannot check distance or time sync without poses")
        else:
            problems.append(f"no {pcsv.name}")
        return take | {"problems": problems}
    try:
        ns, ok, c, reasons, raw = read_all(pcsv)
        check_sidecars(video, ns, ok, take, problems)
    except (OSError, csv.Error, ValueError, TypeError, KeyError, OverflowError) as exc:
        return take | {"problems": problems + [f"invalid capture log: {exc}"]}
    t = (ns - ns[0]) / 1e9 if len(ns) else ns
    if len(t) < 2:
        return take | {"problems": problems + ["the pose log is empty"]}
    tracked = float(ok.mean())
    tc = c[ok]
    steps = np.linalg.norm(np.diff(tc, axis=0), axis=1)
    jumps, largest = tracking_jumps(t[ok], tc)
    if raw is not None:
        take["raw_tracking_jumps"], _ = tracking_jumps(t[ok], raw[ok])
    walked = float(steps.sum())
    take.update(pose_rows=len(t), pose_rate_hz=round((len(t) - 1) / t[-1], 1) if t[-1] else 0,
                pose_span_s=round(float(t[-1]), 2), tracked=round(tracked, 3), lost_reasons=reasons,
                walked_m=round(walked, 2), start_to_end_m=round(float(np.linalg.norm(tc[-1] - tc[0])), 2) if len(tc) else None,
                height_range_m=round(float(np.ptp(tc[:, 1])), 2) if len(tc) else None, tracking_jumps=jumps)
    if tracked < MIN_TRACKED:
        problems.append(f"the phone tracked only {100 * tracked:.0f}% of the take ({reasons})")
    times = np.r_[0., t[ok], t[-1]]
    gaps = np.diff(times)
    if gaps.max() > MAX_SPAN_GAP:
        i = gaps.argmax()
        problems.append(f"no tracked pose for {gaps[i]:.2f} s from {times[i]:.2f} s")
    if jumps:
        take["largest_jump"] = largest
        problems.append(f"{jumps} tracking jumps faster than {MAX_SPEED} m/s. Largest step "
                        f"{largest['step_m']} m in {largest['dt_ms']} ms at {largest['from_s']} s")
    if info and abs(info["duration_s"] - t[-1]) > MAX_SPAN_GAP:
        problems.append(f"the pose log spans {t[-1]:.1f} s but the video is {info['duration_s']:.1f} s")
    for i, (start, name, folder) in enumerate(parts):
        if folder and folder.startswith("stairs"):
            end = parts[i+1][0] if i+1 < len(parts) else np.inf
            heights = c[ok & (t >= start) & (t < end), 1]
            problems.extend(f"{name}: {p}" for p in stairs_problems(name, heights))
    if tape and not np.isclose(walked, tape, rtol=TAPE_TOLERANCE, atol=1e-8):
        problems.append(f"the phone walked {walked:.2f} m against {tape:.2f} m on the tape ({100 * (walked / tape - 1):+.1f}%)")
    if len(tc) > 1:
        draw(video.with_name(video.stem + "_path.png"), c, ok)
    if sync and info and info["duration_s"] > 0 and len(tc) >= 2:
        try:
            take["sync"] = turn_sync(video, info)
            if abs(take["sync"]["video_lag_s"]) > 0.1:
                problems.append("turn timing differs by over 0.1 s: repeat before relying on poses")
        except (ValueError, subprocess.CalledProcessError) as exc:
            problems.append(f"time sync: {exc}")
    return take | {"problems": problems}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--stock", action="store_true", help="allow stock videos without capture-app files")
    ap.add_argument("--decode", action="store_true", help="decode each camera track to the end with FFmpeg")
    ap.add_argument("--sync", action="store_true", help="only for a stationary quarter-turn and return test")
    ap.add_argument("--tape", action="append", default=[], metavar="TAKE=METRES",
                    help="metres walked along a taped line in that take")
    args = ap.parse_args()
    if not args.folder.is_dir():
        ap.error(f"no such folder: {args.folder}")
    videos = capture_files(args.folder)
    if not videos:
        sys.exit(f"No videos in {args.folder}")
    tape = {}
    for spec in args.tape:
        try:
            stem, metres = spec.split("=", 1)
            tape[stem] = float(metres)
        except ValueError:
            ap.error("--tape expects TAKE=METRES")
        if stem not in {v.stem for v in videos} or not np.isfinite(tape[stem]) or tape[stem] <= 0:
            ap.error(f"--tape needs an existing video stem and positive metres: {spec}")
    takes = [check(v, tape.get(v.stem), stock=args.stock, decode=args.decode, sync=args.sync) for v in videos]
    dup = duplicate_stairs([s for k in takes for s in k.get("sections", [k["take"]])])
    for k in takes:
        for name in k.get("sections", [k["take"]]):
            if name in dup:
                k["problems"].append(dup[name])
    (args.folder / "takecheck.json").write_text(json.dumps(takes, indent=1), encoding="utf-8")
    bad = 0
    for k in takes:
        v = k.get("video") or {}
        details = f"{v['width']}x{v['height']} {v['fps']} fps {v['duration_s']:.2f} s" if v else "unreadable video"
        line = f"{k['take']}: {details}"
        if "sections" in k:
            line += " | " + " -> ".join(k["sections"])
        if k.get("stock"):
            line += " (stock, verify path and stair direction by hand)"
        elif "tracked" in k:
            line += (f"; poses {k['pose_rate_hz']} Hz, tracked {100 * k['tracked']:.1f}%, walked {k['walked_m']} m, "
                     f"start-to-end {k['start_to_end_m']} m, marks {k['marks']}")
        if "raw_tracking_jumps" in k:
            line += f"; jumps {k['tracking_jumps']} anchored, {k['raw_tracking_jumps']} raw"
        if "sync" in k:
            line += f"; video lag {k['sync']['video_lag_s']:+.3f} s (correlation {k['sync']['correlation']})"
        print(line)
        for p in k["problems"]:
            print("   FILM AGAIN:", p)
        bad += bool(k["problems"])
    print(f"{len(takes) - bad} of {len(takes)} takes fine")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
