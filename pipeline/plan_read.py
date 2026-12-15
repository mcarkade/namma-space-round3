"""Read place labels from one floor plan image and write a draft for the plan editor."""
import argparse
from dataclasses import dataclass
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
import unicodedata

from folders import floor_number


MIN_CONFIDENCE = 0.50
MATCH_THRESHOLD = 0.86
MAX_SIDE = 1800
KEYWORDS = {
    "item": r"\b(?:water cooler|fountain|notice boards?|printer|vending machine|kiosk|defibrillator|extinguisher)\b",
    "facility": r"\b(?:toilet|restroom|washroom|bathroom|stairs?|staircase|lifts?|elevators?|exit|"
                r"reception|help desk|information desk|parking|first aid)\b",
    "zone": r"\b(?:lobby|courtyard|foyer|wing|zone|garden|concourse|atrium|corridor)\b",
}
DIGITS = str.maketrans("oil", "011")
LETTERS = str.maketrans("01", "oi")
NUMBER_TAIL = re.compile(r"[0-9oil]+$")


@dataclass(frozen=True)
class Label:
    text: str
    box: tuple[float, float, float, float]
    confidence: float

    @property
    def at(self):
        x0, y0, x1, y1 = self.box
        return ((x0 + x1) / 2, (y0 + y1) / 2)

    @property
    def height(self):
        return self.box[3] - self.box[1]


def name_key(value):
    value = re.sub(r"\|(?=\s*\d)", "1", unicodedata.normalize("NFKC", value).casefold())
    return "".join(c for c in value if c.isalnum())


def read_names(path):
    """Return survey names by floor number, or a single list under None for legacy text files."""
    if not path:
        return {}, {}
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() != ".json":
        return {None: list(dict.fromkeys(s.strip() for s in text.splitlines() if name_key(s)))}, {}
    survey = json.loads(text)
    if not isinstance(survey, dict) or not isinstance(survey.get("place_names", {}), dict):
        raise ValueError("place_names must map floor codes to lists of names")
    roster = {}
    for code, names in survey.get("place_names", {}).items():
        if not isinstance(names, list) or not all(isinstance(n, str) and name_key(n) for n in names):
            raise ValueError(f"place_names for {code} must be a list of non-empty names")
        number = floor_number(code)
        if number in roster:
            raise ValueError(f"place_names lists floor {code} twice")
        roster[number] = [n.strip() for n in names]
    return roster, survey.get("floor_names") or {}


def category(name):
    name = re.sub(r"[-_/]+", " ", name.casefold())
    return next((kind for kind, pattern in KEYWORDS.items() if re.search(pattern, name)), "room")


def number_parts(key):
    tail = NUMBER_TAIL.search(key)
    if tail and any(c.isdecimal() for c in tail[0]):
        return key[:tail.start()], tail[0].translate(DIGITS)
    return key, ""


def name_similarity(text, expected, allow_bare=True):
    if text == expected:
        return 1.0
    # Only the OCR side can confuse letters with digits. "Studio 101" ends in 101.
    tail = re.search(r"[0-9]+$", expected)
    name, number = (expected[:tail.start()], tail[0]) if tail else (expected, "")
    typed_name, typed_number = number_parts(text)
    if number and name and text.startswith(name):
        suffix = text[len(name):].translate(DIGITS)
        if suffix.isdecimal():
            typed_name, typed_number = name, suffix
    if number:
        if not typed_number and text and all(c in "oil" for c in text):
            typed_name, typed_number = "", text.translate(DIGITS)
        if typed_number != number:
            return 0.0
        if not typed_name or not name:
            return 0.94 if allow_bare else 0.0
    elif typed_number:
        return 0.0
    typed_name, name = typed_name.translate(LETTERS), name.translate(LETTERS)
    if typed_name == name:
        return 0.98
    if len(name) < 4 or len(typed_name) < 4:
        return 0.0
    return SequenceMatcher(None, typed_name, name, autojunk=False).ratio()


def join_labels(labels):
    x0, y0, x1, y1 = zip(*(label.box for label in labels))
    return Label(" ".join(label.text for label in labels), (min(x0), min(y0), max(x1), max(y1)),
                 min(label.confidence for label in labels))


def label_lines(labels, word_gap):
    remaining = sorted(labels, key=lambda label: (label.at[0], label.at[1]))
    lines = []
    while remaining:
        line = [remaining.pop(0)]
        while remaining:
            a = line[-1]
            neighbours = [b for b in remaining
                          if abs(a.at[1] - b.at[1]) <= 0.5 * max(a.height, b.height)
                          and -0.2 * max(a.height, b.height) <= b.box[0] - a.box[2]
                          <= word_gap * max(a.height, b.height)]
            if not neighbours:
                break
            b = min(neighbours, key=lambda label: label.box[0])
            line.append(b)
            remaining.remove(b)
        lines.append(line)
    return lines


def label_candidates(lines, max_words):
    for line in lines:
        for start in range(len(line)):
            for end in range(start + 1, min(len(line), start + max_words) + 1):
                yield line[start:end], False
    rows = sorted(((join_labels(line), line) for line in lines), key=lambda entry: entry[0].at[1])
    for i, (top, first) in enumerate(rows):
        for bottom, second in rows[i + 1:]:
            height = max(top.height, bottom.height)
            overlap = min(top.box[2], bottom.box[2]) - max(top.box[0], bottom.box[0])
            if top.height * 0.65 <= bottom.at[1] - top.at[1] and overlap > 0 and (
                    -0.2 * height <= bottom.box[1] - top.box[3] <= 0.8 * height):
                yield first + second, True


def match_labels(labels, names, *, threshold=MATCH_THRESHOLD, word_gap=1.5):
    """Return matches, unmatched labels and names without a pin. Each OCR box is used once."""
    lines = label_lines(labels, word_gap)
    if not names:
        return [(label.text, label, 1.0) for label in map(join_labels, lines)], [], []

    names = list({name_key(name): name for name in names if name_key(name)}.values())
    keys = [name_key(name) for name in names]
    bare_numbers = [not name.rstrip().endswith(")") for name in names]
    max_words = max(4, max((len(name.split()) + 1 for name in names), default=0))
    candidates = []
    for boxes, stacked in label_candidates(lines, max_words):
        label = join_labels(boxes)
        key = name_key(label.text)
        ranked = sorted(((name_similarity(key, k, bare_numbers[n]), n) for n, k in enumerate(keys)), reverse=True)
        minimum = max(threshold, 0.98) if stacked else threshold
        if ranked and ranked[0][0] >= minimum and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= 0.035):
            quality, n = ranked[0]
            candidates.append((quality, label.confidence, len(key), boxes, n, label))

    used_boxes = set()
    used_names = set()
    matches = []
    for quality, _, _, boxes, n, label in sorted(candidates, key=lambda row: row[:3], reverse=True):
        if n not in used_names and used_boxes.isdisjoint(boxes):
            matches.append((names[n], label, quality))
            used_names.add(n)
            used_boxes.update(boxes)
    unmatched = [join_labels(line) for line in label_lines([box for box in labels if box not in used_boxes], word_gap)]
    return matches, unmatched, [name for i, name in enumerate(names) if i not in used_names]


def read_image(path):
    import numpy as np
    from PIL import Image, ImageOps

    with Image.open(path) as image:
        image = ImageOps.exif_transpose(image).convert("RGBA")
        paper = Image.new("RGBA", image.size, "white")
        paper.alpha_composite(image)
        return np.array(paper.convert("RGB"))


def prepare_image(image, max_side):
    import cv2

    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    height, width = gray.shape
    if max(height, width) > max_side:
        factor = max_side / max(height, width)
        size = (max(1, round(width * factor)), max(1, round(height * factor)))
        gray = cv2.resize(gray, size, interpolation=cv2.INTER_AREA)
    return cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)


def rapid_ocr(threads=2):
    import rapidocr

    model_dir = Path(rapidocr.__file__).resolve().parent / "models"
    models = {"Det.model_path": model_dir / "PP-OCRv6_det_small.onnx",
              "Rec.model_path": model_dir / "PP-OCRv6_rec_small.onnx"}
    if not all(path.is_file() for path in models.values()):
        raise FileNotFoundError("Install rapidocr==3.10.1 with its bundled ONNX models before going offline.")
    engine = rapidocr.RapidOCR(params={
        **{key: str(path) for key, path in models.items()},
        "Global.use_cls": False, "Global.text_score": 0.0, "Global.log_level": "error",
        "EngineConfig.onnxruntime.intra_op_num_threads": threads,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
    })

    def recognize(image):
        result = engine(image)
        if result.boxes is None:
            return []
        labels = []
        for box, text, confidence in zip(result.boxes, result.txts, result.scores):
            x0, y0 = map(float, box.min(axis=0))
            x1, y1 = map(float, box.max(axis=0))
            labels.append(Label(text, (x0, y0, x1, y1), float(confidence)))
        return labels

    return recognize


def image_point(point, turn, width, height):
    x, y = point
    return ((x, y), (width - 1 - y, x), (width - 1 - x, height - 1 - y), (y, height - 1 - x))[turn]


def read_plan(path, floor, names=(), *, recognize=None, confidence=MIN_CONFIDENCE,
              threshold=MATCH_THRESHOLD, max_side=MAX_SIDE, word_gap=1.5):
    import numpy as np

    floor_number(floor)
    path = Path(path)
    names = list(names)
    original = read_image(path)
    image = prepare_image(original, max_side)
    height, width = image.shape
    original_height, original_width = original.shape[:2]
    recognize = rapid_ocr() if recognize is None else recognize

    def read(turn):
        rotated = np.ascontiguousarray(np.rot90(image, turn))
        labels = [label for label in recognize(rotated) if label.confidence >= confidence and name_key(label.text)]
        matches, unmatched, missing = match_labels(labels, names, threshold=threshold, word_gap=word_gap)
        text_score = sum(len(name_key(label.text)) * label.confidence for label in labels)
        match_score = sum(quality * label.confidence for _, label, quality in matches) if names else 0
        return (match_score, text_score), turn, matches, unmatched, missing

    _, turn, matches, unmatched, missing = max(map(read, range(4)), key=lambda result: result[0])

    def at(label):
        x, y = image_point(label.at, turn, width, height)
        x = (x + 0.5) * original_width / width - 0.5
        y = (y + 0.5) * original_height / height - 0.5
        return [round(min(max(value, 0), bound - 1), 2)
                for value, bound in ((x, original_width), (y, original_height))]

    places = [{"name": name, "category": category(name), "aliases": [], "at": at(label), "read_text": label.text}
              for name, label, _ in matches]
    return {"version": 1, "floors": [{
        "floor": floor.strip().upper(), "image": path.name, "metres_per_unit": None,
        "walkable": [], "stairs": [], "lifts": [], "markers": [], "places": places,
        "image_size": [original_width, original_height],
        "unmatched_labels": [{"text": label.text, "at": at(label)} for label in unmatched],
        "missing_names": missing,
    }]}


def write_draft(path, draft):
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as fp:
            temporary = Path(fp.name)
            json.dump(draft, fp, ensure_ascii=False, indent=2)
            fp.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--floor", required=True, help="floor code from the survey, such as GF or FF")
    parser.add_argument("--names", type=Path, help="survey JSON with place_names or a text file of names for this floor")
    parser.add_argument("--output", type=Path, default=Path("plan-draft.json"))
    parser.add_argument("--min-confidence", type=float, default=MIN_CONFIDENCE)
    parser.add_argument("--match-threshold", type=float, default=MATCH_THRESHOLD)
    parser.add_argument("--max-side", type=int, default=MAX_SIDE, help="longest image side sent to OCR, in pixels")
    parser.add_argument("--word-gap", type=float, default=1.5, help="largest gap between words, in text heights")
    args = parser.parse_args()
    if not (0 <= args.min_confidence <= 1 and 0 < args.match_threshold <= 1 and args.max_side > 0 and args.word_gap > 0):
        parser.error("use confidence and match thresholds in 0–1, with a positive image size and word gap")
    try:
        if args.output.resolve() in {path.resolve() for path in (args.image, args.names) if path is not None}:
            raise ValueError("Choose a different output file for the draft.")
        roster, _ = read_names(args.names)
        names = roster.get(floor_number(args.floor), roster.get(None, []))
        if args.names and not any(map(name_key, names)):
            raise ValueError("The names file has no place names. Add names or run without --names.")
        draft = read_plan(args.image, args.floor, names, confidence=args.min_confidence,
                          threshold=args.match_threshold, max_side=args.max_side, word_gap=args.word_gap)
        write_draft(args.output, draft)
    except (Exception, SystemExit) as exc:
        print(f"Could not read the plan. Add the places by hand in the editor. {exc}", file=sys.stderr)
        return 1
    floor = draft["floors"][0]
    print(f"{len(floor['places'])} draft places, {len(floor['missing_names'])} missing names, "
          f"{len(floor['unmatched_labels'])} unmatched labels. Saved {args.output}.")
    if not floor["places"]:
        print("No places were read. Add them by hand in the editor.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
