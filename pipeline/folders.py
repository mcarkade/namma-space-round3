"""One folder per part of the walk: floor1, stairs1-2, floor2, stairs2-1, ...

Identical floors fold onto each other when frames of one are matched with frames of another, so matching
only crosses floors through the stairs. Each staircase has a folder per direction. Its first half
(in time) belongs to the starting floor and its second half to the destination. Frames may be matched if
they are on the same floor, or within a few stair steps of each other in one stairs folder (around the
half-landing). The two ends of one flight are on different floors and their landings look alike.

Videos take their folder from the file name (R<nn>_<floor>_<Room>.mp4): R01_GF_Corridor.mp4 is floor1,
R05_Stairs_GF-FF.mp4 is stairs1-2, as is StairsA. StairsB uses stairsB1-2.
Floor codes: GF, FF, SF, TF are floors 1 to 4; <n>F is floor n + 1
(4F is floor 5, so 1F is FF); B<n> is a basement, floor 1 - n (B1 is floor0, B2 is floor-1). Stairs are
the only link between floors: a lift ride has no view that ties two floors together. Frames are matched
along the walk and by image retrieval, and `keeper` then drops the pairs this rule does not allow.
"""
import csv
import math
import re
from collections import defaultdict

FLOOR = re.compile(r"floor(-?\d+)$")
STAIRS = re.compile(r"stairs[B-Z]?(-?\d+)-(-?\d+)$")
STAIR_WINDOW = 8
NAMED_FLOORS = {"GF": 1, "FF": 2, "SF": 3, "TF": 4}
FLOOR_CODES = r"(GF|FF|SF|TF|\d+F|B\d+)"
FLOOR_CODE = re.compile(FLOOR_CODES, re.I)
VIDEO_FLOOR = re.compile(rf"R\d+_{FLOOR_CODES}_.+", re.I)
VIDEO_STAIRS = re.compile(rf"R\d+_Stairs((?a:[A-Z])?)_{FLOOR_CODES}-{FLOOR_CODES}(?:_.*)?", re.I)


def floor_number(code):
    """Floor number of a floor code: GF 1, FF 2, SF 3, TF 4, <n>F n + 1, B<n> 1 - n."""
    c = code.strip().upper()
    if not FLOOR_CODE.fullmatch(c):
        raise SystemExit(f"'{code}' is not a floor code (GF, FF, SF, TF, <n>F such as 4F, or B<n> such as B1).")
    if c in NAMED_FLOORS:
        return NAMED_FLOORS[c]
    if c.startswith("B"):
        if int(c[1:]) < 1:
            raise SystemExit(f"'{code}': basements are numbered from B1.")
        return 1 - int(c[1:])
    if int(c[:-1]) < 1:
        raise SystemExit(f"'{code}': use GF for the ground floor.")
    return int(c[:-1]) + 1


def floor_pair(between):
    """(a, b) floor numbers of a stairs entry's 'between', such as 'FF-SF' or 'B1-GF'."""
    codes = between.split("-")
    if len(codes) != 2:
        raise SystemExit(f"stairs between '{between}': give two floor codes, such as GF-FF.")
    return floor_number(codes[0]), floor_number(codes[1])


def parse(folder):
    """('floor', n), ('stairs', a, b), or raise for any other name."""
    if m := FLOOR.fullmatch(folder):
        return ("floor", int(m[1]))
    if m := STAIRS.fullmatch(folder):
        return ("stairs", int(m[1]), int(m[2]))
    raise SystemExit(f"Folder '{folder}' is not a floor or stairs folder (for example floor1, stairs1-2, stairsB1-2).")


def staircase(folder):
    """(letter, lower floor, upper floor, whether the walk goes up) of a stairs folder, None for a floor.
    stairs2-3 and stairs3-2 are the two directions of staircase A; stairsB2-3 is another staircase."""
    k = parse(folder)
    if k[0] != "stairs":
        return None
    a, b = k[1:]
    return folder[6] if folder[6].isalpha() else "A", min(a, b), max(a, b), b > a


def stairs_folder(a, b, letter):
    """Canonical folder for one direction of a staircase."""
    letter = letter.upper()
    suffix = "" if letter in ("", "A") else letter
    return f"stairs{suffix}{a}-{b}"


def video_folder(stem):
    """Folder for a video named like the submission's files, or None: R01_GF_Corridor -> floor1,
    R05_Stairs_GF-FF -> stairs1-2, R06_StairsB_GF-FF -> stairsB1-2. A stairs video joins adjacent floors:
    one that skips a floor or names the same floor twice gets None."""
    if m := VIDEO_STAIRS.fullmatch(stem):
        a, b = floor_number(m[2]), floor_number(m[3])
        return stairs_folder(a, b, m[1]) if abs(a - b) == 1 else None
    if m := VIDEO_FLOOR.fullmatch(stem):
        return f"floor{floor_number(m[1])}"
    return None


def sections(video):
    """Reviewed boundaries in seconds on the original camera clock, never inferred from motion."""
    path = video.with_name(video.stem + "_sections.csv")
    if not path.is_file():
        return [(0., video.stem, video_folder(video.stem))]
    parts = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != ["start_s", "take"]:
            raise ValueError(f"{path.name}: expected start_s,take")
        for row in reader:
            take = (row["take"] or "").strip()
            folder = video_folder(take)
            if not folder or any(c in take for c in "/\\.") or None in row:
                raise ValueError(f"{path.name} row {reader.line_num}: use a take name without an extension")
            start = float(row["start_s"])
            if not math.isfinite(start) or (start <= parts[-1][0] if parts else start != 0):
                raise ValueError(f"{path.name}: start at 0 and increase the times in seconds")
            if parts and parse(parts[-1][2])[-1] != parse(folder)[1]:
                raise ValueError(f"{path.name}: {parts[-1][1]} and {take} do not meet on the same floor")
            parts.append((start, take, folder))
    if len(parts) < 2 or len({name.casefold() for _, name, _ in parts}) != len(parts):
        raise ValueError(f"{path.name}: give each section a distinct take name, or omit the file for one take")
    return parts


def keeper(names, folder_of, window=STAIR_WINDOW):
    """keep(a, b): whether frames a and b can match. Split each stairs folder independently by
    frame count. Frames match on the same floor or within `window` frames in the same stairs folder."""
    by = defaultdict(list)
    for n in names:
        by[folder_of[n]].append(n)
    floor_of, pos = {}, {}
    for f, members in by.items():
        k = parse(f)
        for i, n in enumerate(members):
            pos[n] = i
            floor_of[n] = k[1] if k[0] == "floor" or i < (len(members) + 1) // 2 else k[2]

    def keep(a, b):
        if folder_of[a] == folder_of[b] and folder_of[a].startswith("stairs") and abs(pos[a] - pos[b]) <= window:
            return True
        return floor_of[a] == floor_of[b]
    return keep
