"""Tests for OCR matching, draft output and the real CPU reader on fixture plans."""
from importlib.util import find_spec
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from eval_plan_read import REPO, hostel_sketches, score, synthetic_plans
from plan_read import Label, category, match_labels, rapid_ocr, read_plan


def box(text, x, y, width=42):
    return Label(text, (x, y, x + width, y + 20), 0.9)


class MatchPlaces(unittest.TestCase):
    def test_groups_words_matches_room_forms_and_leaves_notes(self):
        labels = [box("West", 20, 5), box("L0bby", 65, 7), box("I6O", 155, 55),
                  box("VK |65", 20, 105), box("Semnar Room 201", 155, 155), box("Not to scale", 20, 205)]
        matches, unmatched, missing = match_labels(labels, ["West Lobby", "VK 160", "VK 165", "Seminar Room 201", "Lift"])
        self.assertEqual({name for name, *_ in matches}, {"West Lobby", "VK 160", "VK 165", "Seminar Room 201"})
        self.assertEqual([label.text for label in unmatched], ["Not to scale"])
        self.assertEqual(missing, ["Lift"])
        location = next(label.at for name, label, _ in matches if name == "West Lobby")
        self.assertEqual(location, (63.5, 16))

    def test_does_not_change_digits_or_guess_an_ambiguous_bare_number(self):
        labels = [box("165", 10, 10), box("VK 168", 10, 60)]
        names = ["VK 165", "Room 165", "VK 169"]
        matches, unmatched, missing = match_labels(labels, names)
        self.assertEqual(matches, [])
        self.assertEqual([label.text for label in unmatched], ["165", "VK 168"])
        self.assertEqual(missing, names)

    def test_a_number_in_a_parenthetical_location_does_not_name_the_item(self):
        names = ["Washroom 6", "Water cooler (Washroom 6)"]
        matches, _, missing = match_labels([box("6", 40, 40)], names)
        self.assertEqual([name for name, *_ in matches], ["Washroom 6"])
        self.assertEqual(missing, ["Water cooler (Washroom 6)"])

    def test_two_lines_form_one_place_only_when_the_name_agrees(self):
        labels = [box("Workshop", 8, 10, 78), box("210", 20, 36), box("210", 300, 36)]
        matches, unmatched, missing = match_labels(labels, ["Workshop 210"])
        self.assertEqual([(name, label.text) for name, label, _ in matches], [("Workshop 210", "Workshop 210")])
        self.assertEqual([label.at[0] for label in unmatched], [321])
        self.assertEqual(missing, [])

    def test_without_a_list_uses_read_text_and_guesses_categories(self):
        labels = [box("Help", 20, 10), box("Desk", 70, 9)]
        matches, unmatched, missing = match_labels(labels, [])
        self.assertEqual([(name, category(name)) for name, *_ in matches], [("Help Desk", "facility")])
        self.assertEqual([category(name) for name in ("North wing", "VK 160", "Water cooler (Toilet 1)")],
                         ["zone", "room", "item"])
        self.assertEqual((unmatched, missing), ([], []))

    def test_cli_reports_failure_and_keeps_existing_draft(self):
        with TemporaryDirectory() as folder:
            output = Path(folder) / "draft.json"
            output.write_text("existing", encoding="utf-8")
            run = subprocess.run([sys.executable, str(REPO / "pipeline/plan_read.py"), str(output.with_suffix(".png")),
                                  "--floor", "FF", "--output", str(output)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 1)
            self.assertIn("Add the places by hand", run.stderr)
            self.assertEqual(output.read_text(encoding="utf-8"), "existing")


@unittest.skipUnless(find_spec("rapidocr") and find_spec("onnxruntime"), "install the optional OCR dependencies")
class ReadFixtures(unittest.TestCase):
    def test_cpu_engine_reads_rotated_and_perspective_plans_without_network(self):
        with TemporaryDirectory() as folder, patch("requests.sessions.Session.request", side_effect=AssertionError("Network request")):
            engine = rapid_ocr()
            for path, names, truth in synthetic_plans(Path(folder)):
                with self.subTest(plan=path.name):
                    draft = read_plan(path, "FF", names, recognize=engine, max_side=1000)
                    floor, = json.loads(json.dumps(draft))["floors"]
                    _, correct, false = score(floor, truth)
                    self.assertGreaterEqual(correct, 7)
                    self.assertEqual(false, 0)
                    self.assertIn("Security Desk", floor["missing_names"])
                    self.assertIsNone(floor["metres_per_unit"])
                    self.assertIn("NOT TO SCALE", [item["text"] for item in floor["unmatched_labels"]])

    @unittest.skipUnless((REPO / "team/floorplan.json").is_file(), "private rehearsal sketches are separate")
    def test_numbered_and_unnumbered_sketches(self):
        engine = rapid_ocr()
        for path, names, truth in hostel_sketches():
            with self.subTest(plan=path.name):
                floor, = read_plan(path, "FF", names, recognize=engine)["floors"]
                _, correct, false = score(floor, truth)
                self.assertEqual(false, 0)
                if path.name == "floorplan_sketch.png":
                    self.assertLessEqual(len(floor["places"]), 1)
                    self.assertIn("VK 265", floor["missing_names"])
                else:
                    self.assertGreaterEqual(correct, 13)


if __name__ == "__main__":
    unittest.main()
