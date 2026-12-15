"""Add the checked field inputs to a tested code ZIP without rebuilding it or copying the rest of the laptop."""
import argparse
from copy import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from common import VIDEO_EXT
from folders import floor_number, floor_pair, sections, staircase
from survey import validate


def review_stairs(measurements, floors, stairs):
    """Flag missing footage before transfer, while a return to the site is still possible."""
    names = {floor_number(code): name for code, name in measurements["floor_names"].items()}
    seen = {}
    for folder, take in stairs.items():
        letter, low, high, up = staircase(folder)
        if not {f"floor{low}", f"floor{high}"} <= floors:
            raise ValueError(f"{take}: include a corridor or room clip on each floor the stairs connect.")
        seen.setdefault((letter, low, high), set()).add(up)
    links = set()
    for row in measurements.get("stairs", []):
        a, b = sorted(floor_pair(row["between"]))
        letter = row.get("staircase", "A")
        if not isinstance(letter, str) or len(letter) != 1 or letter not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            raise ValueError("Use one capital letter for each staircase, such as A or B.")
        if f"floor{a}" in floors and f"floor{b}" in floors:
            links.add((letter, a, b))
    for letter, a, b in sorted(links | seen.keys()):
        key = (letter, a, b)
        label = f"Stairs {letter} between {names[a]} and {names[b]}"
        if key not in links:
            print(f"Check {label}: no matching survey entry. Verify the staircase letter.")
        directions = seen.get(key, set())
        if len(directions) < 2:
            missing = "both directions"
            if directions:
                missing = "the descent" if True in directions else "the ascent"
            print(f"Check {label}: missing {missing}. Film it if access permits.")


def prepare(base, field, output):
    if output.exists():
        raise ValueError(f"Choose a new filename. {output} already exists.")
    survey = field / "measurements.json"
    measurements = json.loads(survey.read_text(encoding="utf-8-sig"))
    inputs = {"measurements.json": survey}
    for name in ("capture_log.csv", "plan/plan.json"):
        if (field / name).is_file():
            inputs[name] = field / name
    videos = field / "videos"
    diagnostics = {videos / "takecheck.json"}
    clips = sorted(p for p in videos.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXT)
    if not clips:
        raise ValueError("Put the accepted videos directly under field/videos/.")
    for video in clips:
        inputs["videos/" + video.name] = video
        diagnostics.add(video.with_name(video.stem + "_path.png"))
        for suffix in ("_poses.csv", "_marks.csv", "_meta.json", "_sections.csv"):
            sidecar = video.with_name(video.stem + suffix)
            if sidecar.is_file():
                inputs["videos/" + sidecar.name] = sidecar
    extra = [p.name for p in videos.iterdir() if p not in diagnostics and "videos/" + p.name not in inputs]
    if extra:
        raise ValueError("Move unmatched files and subfolders outside field/videos/: " + ", ".join(extra))
    floors, stairs = set(), {}
    try:
        for video in clips:
            for _, take, folder in sections(video):
                if not folder:
                    raise ValueError(f"{video.name}: use the stock import or a valid floor or staircase name.")
                if folder.startswith("floor"):
                    floors.add(folder)
                elif folder in stairs:
                    raise ValueError(f"{stairs[folder]} and {take} cover the same stair direction. Keep one or check the staircase letter.")
                else:
                    stairs[folder] = take
        validate(measurements, floors, packing=True)
        review_stairs(measurements, floors, stairs)
    except SystemExit as exc:
        raise ValueError(str(exc)) from exc
    print("People masking:", "on" if measurements.get("people_present") else "off")
    print(f"Checked {len(clips)} video(s), {len(floors)} floor(s) and {len(stairs)} stair direction(s).")
    prefix = "namma_space/input/"
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        packed = Path(tmp) / "venue.zip"
        with zipfile.ZipFile(base) as source, zipfile.ZipFile(packed, "w") as target:
            if "namma_space/namma.sh" not in source.namelist():
                raise ValueError("Use the clean Namma Space handover ZIP as the base.")
            for entry in source.infolist():
                name = entry.filename
                if name.startswith(prefix) and not entry.is_dir():
                    if name == prefix + "capture_log.csv" and "capture_log.csv" in inputs:
                        continue
                    if name.removeprefix(prefix) not in {"capture_log.csv", "measurements_template.json", "README.txt"}:
                        raise ValueError(f"Already contains input {name}. Use a clean base ZIP.")
                with source.open(entry) as src, target.open(copy(entry), "w", force_zip64=True) as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
            for name, path in inputs.items():
                target.write(path, prefix + name)
        with zipfile.ZipFile(packed) as archive:
            if bad := archive.testzip():
                raise ValueError(f"CRC failed for {bad}")
        packed.rename(output)
    print(f"Verified {output} with {len(inputs)} input files")
    if "plan/plan.json" in inputs:
        print("Included input/plan/plan.json. The launcher will use it for place suggestions.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("base", "field", "output"):
        parser.add_argument(arg, type=Path)
    try:
        prepare(**vars(parser.parse_args()))
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        parser.error(str(exc))
