"""Prepare stock videos after filming. Keep the original files and names.

    python pipeline/ingest.py PHONE_FOLDER --field field --guide

Answer the questions or omit --guide for a spreadsheet. With the spreadsheet,
the first run lists the videos in field/walk.csv. Add the floor for each clip, the
destination floor for stairs and any notes. Write skip for rejected takes.
Repeat the command to create videos/, capture_log.csv and a survey to fill in.

For the earlier submission format:

The phone files are copied byte for byte under their submission names; nothing is converted or
re-saved, and each copy is checked against the original by SHA-256. A names file maps each phone file
to its new name, one per line, with optional notes after a second tab or two spaces:

    IMG_5001.MOV  R01_GF_Corridor
    IMG_5002.MOV  R02_GF_CommonRoom   perimeter, corners, low pass, centre turn
    IMG_5003.MOV  R03_Stairs_GF-FF
    IMG_5010.JPG  FloorPlan_GF        tape measurements L1-L6

The new name keeps the phone's own extension. The log's device, resolution, frame rate, date and
duration come from each file's metadata.

    python pipeline/ingest.py PHONE_FOLDER --names names.txt --out raw_capture
"""
import argparse
import csv
import hashlib
import json
import math
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from common import VIDEO_EXT, ffprobe, log, natural_key
from folders import FLOOR_CODES, VIDEO_STAIRS, floor_number

FLOORS = {"GF": "Ground", "FF": "First", "SF": "Second", "TF": "Third"}


def floor_label(code):
    """GF Ground, FF First, ..., 4F 4th, 11F 11th, 22F 22nd, B1 Basement 1."""
    c = code.upper()
    if c in FLOORS:
        return FLOORS[c]
    if c.startswith("B"):
        return f"Basement {int(c[1:])}"
    n = int(c[:-1])
    end = "th" if n % 100 in (11, 12, 13) else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{end}"
COLUMNS = ["file", "room", "floor", "device", "resolution_fps", "exposure_focus_locked", "lighting",
           "capture_date", "duration", "original_phone_filename", "notes"]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def words(camel):
    """CommonRoom -> Common room."""
    parts = re.findall(r"[A-Z][a-z]*|[a-z]+|\d+", camel)
    return " ".join([parts[0]] + [p.lower() for p in parts[1:]]) if parts else camel


def room_and_floor(stem):
    if m := VIDEO_STAIRS.fullmatch(stem):
        letter = m[1].upper()
        room = "Staircase" if letter in ("", "A") else f"Staircase {letter}"
        return room, f"{floor_label(m[2])} to {floor_label(m[3])}"
    if m := re.fullmatch(rf"R\d+_{FLOOR_CODES}_(.+)", stem, re.I):
        return words(m[2]), floor_label(m[1])
    if m := re.fullmatch(rf"FloorPlan_{FLOOR_CODES}", stem, re.I):
        return "Floor plan", floor_label(m[1])
    raise SystemExit(f"'{stem}' is not named R<nn>_<floor>_<Room>, R<nn>_Stairs[letter]_<from>-<to> or FloorPlan_<floor> "
                     "(floor codes GF, FF, SF, TF, <n>F such as 4F, or B<n> such as B1).")


def probe(path, tz):
    out = json.loads(subprocess.run(
        [ffprobe(), "-v", "error", "-show_entries", "format=duration:format_tags:stream=codec_type,width,height,"
         "avg_frame_rate:stream_side_data=rotation", "-of", "json", str(path)],
        capture_output=True, text=True, check=True).stdout)
    tags = {k.lower(): v for k, v in out.get("format", {}).get("tags", {}).items()}
    make = tags.get("com.apple.quicktime.make") or tags.get("com.android.manufacturer") or ""
    model = tags.get("com.apple.quicktime.model") or tags.get("com.android.model") or ""
    device = " ".join(x for x in (make if make.lower() != "apple" else "", model) if x).strip()
    when = tags.get("com.apple.quicktime.creationdate")
    if when:
        date = when[:10]
    elif tags.get("creation_time"):
        t = datetime.fromisoformat(tags["creation_time"].replace("Z", "+00:00"))
        date = (t.astimezone(timezone(tz))).date().isoformat()
    else:
        date = datetime.fromtimestamp(path.stat().st_mtime).date().isoformat()
    video = next((s for s in out.get("streams", []) if s.get("codec_type") == "video"), None)
    if video is None or "duration" not in out.get("format", {}) or path.suffix.lower() in {".jpg", ".jpeg", ".heic", ".png"}:
        return device, "photo", date, "n/a"
    num, den = (int(x) for x in video["avg_frame_rate"].split("/"))
    fps = round(num / den) if den else 0
    w, h = sorted((video["width"], video["height"]), reverse=True)
    res = "4K" if w >= 3800 else ("1080p" if w >= 1900 else f"{w}x{h}")
    secs = round(float(out["format"]["duration"]))
    return device, f"{res} {fps}fps", date, f"{secs // 60}:{secs % 60:02d}"


def floor_code(value):
    code = value.strip().upper()
    if code.isdecimal():
        code = "GF" if int(code) == 0 else f"{int(code)}F"
    level = floor_number(code) - 1
    return list(FLOORS)[level] if 0 <= level < len(FLOORS) else code


def prompt(label, default="", parse=str):
    while True:
        answer = input(label + (f" [{default}]" if default else "") + ": ").strip()
        try:
            return parse(answer or default)
        except (ValueError, SystemExit) as exc:
            print(f"  {exc}")


def walk_part(text, expected=None):
    data, _, notes = text.partition(",")
    parts = data.upper().split()
    if not 1 <= len(parts) <= 3 or (len(parts) == 3 and not re.fullmatch("[A-Z]", parts[2])):
        raise ValueError("Enter a floor or two adjacent floors with an optional staircase letter.")
    a = floor_code(parts[0])
    b = floor_code(parts[1]) if len(parts) >= 2 else ""
    if b and abs(floor_number(a) - floor_number(b)) != 1:
        raise ValueError("A staircase clip must join adjacent floors.")
    if expected and a != expected:
        raise ValueError(f"The last part ends on {expected}. Start there or correct the last part.")
    return dict(floor=a, to_floor=b, staircase=parts[2] if len(parts) == 3 else "", notes=notes.strip())


def seconds(text, last):
    if not text:
        return None
    minutes, sep, rest = text.rpartition(":")
    value = float(rest)
    if sep:
        if not minutes.isdecimal() or not 0 <= value < 60:
            raise ValueError("Use minutes:seconds, such as 1:25.")
        value += 60 * int(minutes)
    if not math.isfinite(value) or value - last < 6:
        raise ValueError("Use elapsed time from the start. Allow at least 6 seconds for each part.")
    return value


def timed_walk(video):
    print("Enter the floor or staircase for each part. Use elapsed time from the start of the video.")
    print("Type back to correct the previous answer.")
    rows = []
    while True:
        start, expected = 0, None
        if rows:
            last = rows[-1]
            expected = last["to_floor"] or last["floor"]
            start = prompt("Next change in m:ss or seconds (Enter to finish)",
                           parse=lambda t: "back" if t.lower() == "back" else seconds(t, float(last["start_s"])))
            if start is None:
                return rows
            if start == "back":
                last = rows.pop()
                start = float(last["start_s"])
                expected = (rows[-1]["to_floor"] or rows[-1]["floor"]) if rows else None
        part = prompt(f"At {start:g} seconds",
                      parse=lambda t: None if rows and t.lower() == "back" else walk_part(t, expected))
        if part is None:
            continue
        rows.append(dict(video=video, start_s=f"{start:g}", **part))


def guide_clips(sheet, columns, grouped):
    print("\nEnter the floor for each clip (0 ground, 1 first, B1 basement) or skip.")
    print("For stairs enter both floors, e.g. 0 1 for up, 1 0 for down. Add B for a second staircase.")
    print("For one video spanning several floors, type multi. You will be asked when each part starts.")
    print("Add optional notes after a comma, e.g. 0, lobby to library and back.\n")
    for video, group in grouped.items():
        row = group[0]
        previous = " ".join(filter(None, (row["floor"], row["to_floor"], row["staircase"])))
        if row["notes"]:
            previous += ", " + row["notes"]
        if len(group) > 1:
            print("Saved timing:", " | ".join(f"{r['start_s']}s {r['floor']} {r['to_floor']} {r['staircase']}" for r in group))
            previous = "keep"

        def parse(answer):
            if answer.lower() == "keep" and len(group) > 1:
                return group
            if answer.lower() == "multi":
                return timed_walk(video)
            if answer.lower() == "skip":
                return [dict(video=video, floor="skip")]
            return [{**row, **walk_part(answer), "start_s": ""}]

        grouped[video] = prompt(video, previous, parse)
        temp = sheet.with_suffix(".tmp")
        with temp.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, columns)
            writer.writeheader()
            writer.writerows(r for parts in grouped.values() for r in parts)
        temp.replace(sheet)


def guide_survey(path):
    from survey import validate

    def numbers(text, kind=float):
        values = [kind(n) for n in text.replace(",", " ").split()]
        if not values or not all(math.isfinite(n) and n > 0 for n in values):
            raise ValueError("Use positive numbers separated by spaces.")
        return values

    def height(text):
        values = numbers(text)
        if len(values) != 1:
            raise ValueError("Enter one height in centimetres.")
        return values[0]

    def yes_no(text):
        if text.lower() not in ("y", "yes", "n", "no"):
            raise ValueError("Enter y or n.")
        return text.lower().startswith("y")

    meas = json.loads(path.read_text(encoding="utf-8-sig"))
    print("\nUse your measurements. Press Enter to accept a value in brackets.")
    meas["camera_height_cm"] = prompt("Floor to camera lens, cm", str(meas.get("camera_height_cm") or ""), height)
    meas["people_present"] = prompt("Were people visible? y enables masking", "y" if meas.get("people_present") else "n", yes_no)
    for code, name in meas["floor_names"].items():
        meas["floor_names"][code] = prompt(f"Display name for {code}", name)
        names = prompt(f"{code} destinations, separated by commas (can add later)", ", ".join(meas["place_names"][code]))
        meas["place_names"][code] = [n.strip() for n in names.split(",") if n.strip()]
    for stair in meas["stairs"]:
        print(f"\nStaircase {stair['staircase']} between {stair['between']}. Count rises starting downstairs.")
        flights = stair.get("flights") or [stair.get("steps")]
        counts = prompt("Rises per flight, separated by spaces, or the total", " ".join(str(n) for n in flights if n),
                        lambda s: numbers(s, int))
        stair["steps"] = sum(counts)
        if len(counts) > 1:
            stair["flights"] = counts
        else:
            stair.pop("flights", None)
        stair["riser_cm"] = prompt("Height of one rise in cm, or several readings",
                                   " ".join(str(n) for n in stair["riser_cm"] if n), numbers)
    validate(meas, [f"floor{floor_number(code)}" for code in meas["floor_names"]], packing=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(meas, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(path)
    log(f"Saved {path}. People masking is {'on' if meas['people_present'] else 'off'}.")


def stock_walk(source, field, guide=False):
    """Use the filmed order, not handwritten file names. A fresh field directory is one batch."""
    files = {p.name: p for p in sorted(source.iterdir(), key=natural_key)
             if p.is_file() and p.suffix.lower() in VIDEO_EXT}
    if not files:
        raise SystemExit(f"No videos directly in {source}")
    field.mkdir(exist_ok=True, parents=True)
    sheet = field / "walk.csv"
    columns = ["video", "floor", "to_floor", "staircase", "start_marker", "end_marker", "notes", "start_s"]
    if not sheet.exists():
        with sheet.open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, columns)
            writer.writeheader()
            writer.writerows({"video": name} for name in files)
        if not guide:
            log(f"Fill in {sheet}. Use 0 for ground, 1 for first, B1 for basement, or skip. "
                "For stairs add to_floor and a letter if needed. Save and run the same command again.")
            return

    with sheet.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames not in (columns, columns[:-1]):
            raise SystemExit(f"Keep the original columns in {sheet}: {', '.join(columns)}")
        grouped = {}
        for row in reader:
            if None in row:
                raise SystemExit(f"Check the columns in {sheet} at row {reader.line_num}.")
            grouped.setdefault(row["video"], []).append(row)
    if set(grouped) != set(files):
        raise SystemExit("The video list has changed. Use a fresh field folder or update the source list in walk.csv.")
    if guide:
        guide_clips(sheet, columns, grouped)
    takes, floors, links, directions = [], set(), {}, set()
    index = {}
    rows = (r for group in grouped.values() for r in group)
    for i, row in enumerate(rows, 1):
        src = files[row["video"]]
        if None in row or not (row["floor"] or "").strip():
            raise SystemExit(f"{src.name}: enter a floor or skip in walk.csv.")
        if row["floor"].strip().lower() == "skip":
            if len(grouped[src.name]) > 1:
                raise SystemExit(f"{src.name}: skip a whole video, or keep every timed part.")
            continue
        if any(src.with_name(src.stem + suffix).exists() for suffix in ("_meta.json", "_poses.csv", "_marks.csv", "_sections.csv")):
            raise SystemExit(f"{src.name}: --field is for stock clips only. Keep app or timed files with their logs.")
        a = floor_code(row["floor"])
        tag = (row["staircase"] or "").strip().upper()
        name, level, area = f"R{i:02}_{a}_Walk", a, "Walk"
        b = a
        if (row["to_floor"] or "").strip():
            b = floor_code(row["to_floor"])
            tag = tag or "A"
            if not re.fullmatch("[A-Z]", tag) or abs(floor_number(a) - floor_number(b)) != 1:
                raise SystemExit(f"{src.name}: use adjacent floors and one staircase letter.")
            if (a, b, tag) in directions:
                raise SystemExit(f"{src.name}: repeated stairs. Mark the extra take skip or use another staircase letter.")
            directions.add((a, b, tag))
            pair = "-".join(sorted([a, b], key=floor_number))
            links[pair, tag] = dict(between=pair, staircase=tag, riser_cm=[None], steps=None)
            name, level, area = f"R{i:02}_Stairs{tag}_{a}-{b}", f"{a}-{b}", f"Stairs {tag}"
        else:
            if tag:
                raise SystemExit(f"{src.name}: fill to_floor for stairs, or leave staircase blank.")
            floors.add(a)
        entries = index.setdefault(src, [])
        start = (row.get("start_s") or "").strip()
        if entries:
            if not start or a != entries[-1][2]:
                raise SystemExit(f"{src.name}: each part needs its start time and must continue from the previous floor.")
            start = seconds(start, entries[-1][0])
        elif start and float(start) != 0:
            raise SystemExit(f"{src.name}: the first part starts at 0 seconds.")
        else:
            start = 0
        entries.append((start, name, b))
        takes.append(dict(take=name, floor=level, area=area, start_marker=row.get("start_marker") or "",
                          end_marker=row.get("end_marker") or "", original_file=src.name, pose_file="",
                          notes=row.get("notes") or "", verdict="keep"))

    if not floors or any(a not in floors or b not in floors for a, b, _ in directions):
        raise SystemExit("Include a corridor or room clip on each floor connected by stairs.")
    for a, b, tag in directions:
        if (b, a, tag) not in directions:
            log(f"Only one direction on stairs {tag} between {a} and {b}. Film the return if possible.")
    videos = field / "videos"
    videos.mkdir(exist_ok=True)
    targets = {parts[0][1] + src.suffix: src for src, parts in index.items()}
    if any(p.name not in targets for p in videos.iterdir() if p.suffix.lower() in VIDEO_EXT):
        raise SystemExit("The route changed. Use a fresh field folder to keep older copies separate.")
    for name, src in targets.items():
        dst = videos / name
        if not dst.exists():
            shutil.copy2(src, dst)
        if sha256(src) != sha256(dst):
            raise SystemExit(f"{name}: copy differs from {src.name}. Check the files or use a fresh field folder.")
        parts = index[src]
        timing = dst.with_name(dst.stem + "_sections.csv")
        if len(parts) > 1:
            temp = timing.with_suffix(".tmp")
            with temp.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["start_s", "take"])
                writer.writerows((f"{start:g}", take) for start, take, _ in parts)
            temp.replace(timing)
        elif timing.exists():
            raise SystemExit(f"{name}: this copy has a previous timing file. Use a fresh field folder.")
        log(f"{src.name} -> {name}: checksum OK, {len(parts)} part(s)")
    with (field / "capture_log.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, list(takes[0]))
        writer.writeheader()
        writer.writerows(takes)
    survey = field / "measurements.json"
    if not survey.exists():
        names = {k: floor_label(k) + " floor" for k in sorted(floors, key=floor_number)}
        data = dict(camera_height_cm=None, people_present=False, stairs=list(links.values()),
                    floor_names=names, place_names={k: [] for k in names}, lengths=[])
        survey.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    if guide:
        stored = json.loads(survey.read_text(encoding="utf-8-sig"))
        if (set(stored["floor_names"]) != floors or
                {(s["between"], s.get("staircase", "A")) for s in stored["stairs"]} != set(links)):
            raise SystemExit("The floors or staircases changed. Use a fresh field folder for this walk.")
        guide_survey(survey)
        print(f'Next, check all clips with python pipeline/takecheck.py "{videos}" --stock --decode')
    else:
        log(f"Review {survey}. Fill heights in cm, stair counts and place names. "
            "Does anyone appear? Set people_present to true to mask people during the build.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", type=Path, help="folder with the files copied off the phone")
    ap.add_argument("--field", type=Path, help="prepare a field folder from stock camera clips")
    ap.add_argument("--guide", action="store_true", help="ask for the walk and measurements without editing files")
    ap.add_argument("--names", type=Path, help="phone file name -> submission name, one per line")
    ap.add_argument("--out", type=Path, help="raw_capture folder to fill")
    ap.add_argument("--device", help="device name when the files do not record it (some Android phones)")
    ap.add_argument("--lighting", default="unknown")
    ap.add_argument("--locked", default="unknown", help="exposure and focus locked (yes/no)")
    ap.add_argument("--utc-offset", type=float, default=5.5, help="local time zone for the capture date (hours)")
    args = ap.parse_args()
    if args.field:
        if args.names or args.out:
            ap.error("Use --field alone or supply --names and --out together.")
        try:
            return stock_walk(args.source, args.field, args.guide)
        except (EOFError, KeyboardInterrupt):
            raise SystemExit("Stopped. Repeat the same command to resume from the walk log.")
        except (OSError, ValueError) as exc:
            ap.error(str(exc))
    if args.guide:
        ap.error("Use --guide with --field and a new folder name.")
    if not args.names or not args.out:
        ap.error("Choose --field or supply both --names and --out.")

    tz = timedelta(hours=args.utc_offset)
    args.out.mkdir(parents=True, exist_ok=True)
    rows = []
    for line in args.names.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = re.split(r"\t| {2,}", line.strip(), maxsplit=2)
        if len(parts) < 2:
            raise SystemExit(f"Need '<phone file>  <new name>' on: {line}")
        original, stem = parts[0], Path(parts[1]).stem
        notes = parts[2] if len(parts) > 2 else ""
        src = args.source / original
        if not src.exists():
            raise SystemExit(f"{src} not found")
        room, floor = room_and_floor(stem)
        dst = args.out / (stem + src.suffix)
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            shutil.copy2(src, dst)
        if sha256(src) != sha256(dst):
            raise SystemExit(f"{dst.name}: copy differs from {original}")
        device, res, date, duration = probe(dst, tz)
        is_photo = res == "photo"
        rows.append({"file": dst.name, "room": room, "floor": floor, "device": device or args.device or "",
                     "resolution_fps": res, "exposure_focus_locked": "n/a" if is_photo else args.locked,
                     "lighting": "n/a" if is_photo else args.lighting, "capture_date": date, "duration": duration,
                     "original_phone_filename": original, "notes": notes})
        log(f"{original} -> {dst.name}: {res}, {duration}, {device or args.device or 'device unknown'}, checksum OK")
    rows.sort(key=lambda r: (not r["file"].startswith("R"), r["file"]))
    with open(args.out / "capture_log.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    missing = [r["file"] for r in rows if not r["device"]]
    if missing:
        log(f"No device recorded in {', '.join(missing)}; give --device")
    log(f"Wrote {len(rows)} rows to {args.out / 'capture_log.csv'}")


if __name__ == "__main__":
    main()
