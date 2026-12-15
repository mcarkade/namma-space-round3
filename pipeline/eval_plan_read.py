"""Generate two printed plans and compare OCR engines on them and the three hostel sketches."""
import argparse
import csv
from dataclasses import dataclass
from io import BytesIO, StringIO
import math
from pathlib import Path
import subprocess
from time import perf_counter

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from common import read_json
from plan_read import Label, name_key, name_similarity, rapid_ocr, read_plan


REPO = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Witness:
    name: str
    printed: str
    at: tuple[float, float]
    radius: float = 58

    def contains(self, at):
        return math.dist(self.at, at) <= self.radius


def synthetic_plans(output):
    labels = [("Reception", "Reception"), ("Room 301", "301"), ("West Lobby", "West Lobby"),
              ("Water Cooler", "Water Cooler"), ("Workshop 210", "Workshop\n210"),
              ("First Aid", "First Aid"), ("Room 302", "Room 302"), ("Lift", "Lift")]
    image = Image.new("RGB", (1200, 730), (244, 244, 240))
    drawing = ImageDraw.Draw(image)
    drawing.rectangle((32, 44, 1168, 686), outline="#444444", width=4)
    drawing.line((32, 294, 1168, 294), fill="#525252", width=4)
    drawing.line((32, 436, 1168, 436), fill="#525252", width=4)
    for x in (316, 600, 884):
        drawing.line((x, 44, x, 294), fill="#525252", width=4)
        drawing.line((x, 436, x, 686), fill="#525252", width=4)
    font = ImageFont.load_default(size=34)
    points = [(174 + 284 * col, y) for y in (162, 556) for col in range(4)]
    for (x, y), (_, ink) in zip(points, labels):
        for i, line in enumerate(ink.splitlines()):
            dy = 31 * (i - (len(ink.splitlines()) - 1) / 2)
            drawing.text((x, y + dy), line, font=font, fill="#282828", anchor="mm")
    drawing.text((570, 370), "NOT TO SCALE", font=ImageFont.load_default(size=24), fill="#303030", anchor="mm")

    rotated = output / "printed_rotated.png"
    image.transpose(Image.Transpose.ROTATE_90).save(rotated)
    width, height = image.size
    rotation = np.float32([[0, 1, 0], [-1, 0, width - 1], [0, 0, 1]])

    photo = output / "printed_photo.jpg"
    corners = np.float32([[0, 0], [width-1, 0], [width-1, height-1], [0, height-1]])
    transform = cv2.getPerspectiveTransform(corners, np.float32([[108, 30], [1175, 153], [1218, 766], [38, 697]]))
    photographed = cv2.warpPerspective(np.asarray(image), transform, (1280, 810), borderValue=(91, 89, 86))
    shadow = np.linspace(0.59, 0.92, photographed.shape[1])[None, :, None]
    photographed = np.uint8(np.clip(photographed * shadow + 26, 0, 255))
    Image.fromarray(cv2.GaussianBlur(photographed, (9, 9), 1.7)).save(photo, quality=68)

    roster = [name for name, _ in labels] + ["Security Desk"]
    for path, matrix in ((rotated, rotation), (photo, transform)):
        locations = cv2.perspectiveTransform(np.asarray([points], dtype=np.float32), matrix)[0]
        truth = [Witness(name, ink, tuple(map(float, at))) for (name, ink), at in zip(labels, locations)]
        yield path, roster, truth


def hostel_sketches():
    floors = read_json(REPO / "team/floorplan.json")["floors"]
    points = [
        [(137, 99), (146, 208), (158, 282), (155, 398), (159, 486), (57, 693), (145, 865),
         (140, 981), (125, 1066), (796, 283), (831, 369), (831, 461), (828, 562), (850, 659),
         (818, 771), (819, 871), (819, 967), (779, 1070)],
        [(123, 98), (124, 204), (139, 292), (121, 412), (124, 501), (35, 714), (135, 901),
         (127, 1023), (113, 1113), (793, 283), (842, 404), (838, 500), (845, 605), (864, 676),
         (830, 804), (839, 907), (831, 1007), (791, 1115)],
    ]
    for floor, centres in zip(floors, points):
        truth = []
        names = []
        for entry, at in zip(floor["side_a"] + floor["side_b"], centres, strict=True):
            name = entry["name"]
            ink = name.rsplit(" ", 1)[-1] if name.startswith(("Washroom", "Common room")) else name
            truth.append(Witness(name, ink, at, 75 if name == "Stairs" else 58))
            names.append(name)
            if name.startswith("Washroom"):
                names.append(f"Water cooler ({name})")
        yield REPO / f"team/floorplan_{floor['rooms']}.png", names, truth

    # The unnumbered sketch repeats room types. Its words can be scored, but only Stairs identifies a place.
    left = [("Locked Room", (331, y)) for y in (133, 240, 345, 450, 556, 940, 1045, 1152)]
    right = [("Locked Room", (680, y)) for y in (426, 533, 638, 830, 936, 1042)]
    generic = left + right + [("Common Room", (223, 726)), ("Wash Room", (670, 322)), ("Wash Room", (670, 1150))]
    truth = [Witness("", text, at, 72) for text, at in generic] + [Witness("Stairs", "Stairs", (846, 714), 86)]
    yield REPO / "team/floorplan_sketch.png", names, truth


def tesseract(executable):
    def recognize(image):
        # Tesseract groups blocks before reading words. Remove long straight plan lines from that input.
        _, ink = cv2.threshold(image, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
        length = max(1, round(min(image.shape) * 0.14))
        horizontal = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, length), dtype=np.uint8))
        vertical = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((length, 1), dtype=np.uint8))
        walls = cv2.dilate(horizontal | vertical, np.ones((3, 3), dtype=np.uint8))
        image = cv2.inpaint(image, walls, 4, cv2.INPAINT_TELEA)
        png = BytesIO()
        Image.fromarray(image).save(png, format="PNG", compress_level=1)
        result = subprocess.run([executable, "stdin", "stdout", "-l", "eng", "--psm", "11", "tsv"],
                                input=png.getvalue(), capture_output=True, check=True, timeout=30)
        rows = csv.DictReader(StringIO(result.stdout.decode("utf-8")), delimiter="\t")
        labels = []
        for row in rows:
            if row["level"] != "5" or not row["text"].strip():
                continue
            x, y, width, height = (int(row[key]) for key in ("left", "top", "width", "height"))
            labels.append(Label(row["text"], (x, y, x + width, y + height), float(row["conf"]) / 100))
        return labels
    return recognize


def reads_witness(parts, truth):
    nearby = [p for p in parts if truth.contains(p["at"])]
    expected = name_key(truth.printed)
    for part in nearby:
        if name_similarity(name_key(part["text"]), expected) >= 0.98:
            return True
    # Some engines detect the two lines of a label separately.
    nearby.sort(key=lambda p: (p["at"][1], p["at"][0]))
    return any(name_similarity(name_key(f"{a['text']} {b['text']}"), expected) >= 0.98
               for i, a in enumerate(nearby) for b in nearby[i + 1:])


def score(floor, truth):
    parts = floor["unmatched_labels"] + [{"text": p["read_text"], "at": p["at"]} for p in floor["places"]]
    read = sum(reads_witness(parts, witness) for witness in truth)
    by_name = {witness.name: witness for witness in truth if witness.name}
    correct = sum(p["name"] in by_name and by_name[p["name"]].contains(p["at"]) for p in floor["places"])
    return read, correct, len(floor["places"]) - correct


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="scratch directory for the generated plans")
    parser.add_argument("--tesseract", default="tesseract", help="Tesseract executable")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    sketches = hostel_sketches() if (REPO / "team/floorplan.json").is_file() else []
    fixtures = [*sketches, *synthetic_plans(args.output)]
    print("| Engine | Plan | Labels read / written | Correct / roster | False matches | Seconds |", flush=True)
    print("|---|---|---:|---:|---:|---:|", flush=True)
    for engine, recognize in [("RapidOCR", rapid_ocr()), ("Tesseract", tesseract(args.tesseract))]:
        recognize(np.full((80, 240), 255, dtype=np.uint8))
        for path, names, truth in fixtures:
            start = perf_counter()
            floor, = read_plan(path, "FF", names, recognize=recognize)["floors"]
            elapsed = perf_counter() - start
            read, correct, false = score(floor, truth)
            print(f"| {engine} | {path.name} | {read}/{len(truth)} | {correct}/{len(names)} | {false} | {elapsed:.2f} |", flush=True)


if __name__ == "__main__":
    main()
