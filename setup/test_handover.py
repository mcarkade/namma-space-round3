"""Exercise the Linux launcher with stand-ins for NVIDIA, the runtime and reconstruction."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import zipfile

from prepare_venue import prepare, review_stairs


class Handover(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="Namma test ")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name) / "extracted code"
        self.root.mkdir()
        shutil.copy(Path(__file__).resolve().parents[1] / "namma.sh", self.root)
        for path in ("input/videos/first floor/01.avi", "input/measurements.json", "viewer/dist/index.html",
                     "viewer/dist/scenes/unrelated/manifest.json", "namma-image.tar.gz"):
            file = self.root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        self.tool("nvidia-smi", "echo 'GPU, 6000, 8.0, 570.1'")
        self.tool("df", "printf 'Available\\n100000000\\n'")
        for name in ("docker", "apptainer"):
            self.tool(name, """
case "$1" in
  info) exit 0 ;;
  image) exit 1 ;;
  load) touch "$ROOT/loaded"; exit 0 ;;
  run|exec) ;;
  *) exit 42 ;;
esac
while [ "$1" != python ]; do shift; done
shift
if [ "$1" = -c ]; then echo "container ok"; exit 0; fi
printf '%s\\n' "$@" > "$ROOT/args"
if grep -qx -- --check "$ROOT/args"; then exit 5; fi
if [ -f "$ROOT/missing-scene" ]; then exit 0; fi
mkdir -p "$ROOT/viewer/public/scenes/venue" "$ROOT/output/work/venue/stage/public/scenes"
touch "$ROOT/viewer/public/scenes/venue/manifest.json"
echo '[{"id":"venue"}]' > "$ROOT/output/work/venue/stage/public/scenes/index.json"
""")

    def tool(self, name, body):
        path = self.root / name
        path.write_text("#!/bin/bash\nset -eu\n" + body + "\n")
        path.chmod(0o755)

    def launch(self, *args, expected=0, **env):
        result = subprocess.run(["bash", self.root / "namma.sh", *args], cwd=self.root.parent,
                                env={"PATH": f"{self.root}:/usr/bin:/bin", "ROOT": str(self.root), **env},
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        path = self.root / "args"
        return path.read_text().splitlines() if path.exists() else []

    def test_packed_plan_and_override(self):
        plan = self.root / "input/plan/plan.json"
        plan.parent.mkdir(parents=True)
        plan.write_text("{}")
        args = self.launch()
        self.assertEqual(args[args.index("--plan") + 1], str(plan))
        alternate = self.root / "other plan.json"
        alternate.write_text("{}")
        args = self.launch("--plan", alternate)
        self.assertEqual(args[args.index("--plan") + 1], str(alternate))
        self.assertEqual(args.count("--plan"), 1)

    def test_only_reviewed_inputs_join_the_code_zip(self):
        base, output = self.root / "base.zip", self.root / "venue.zip"
        with zipfile.ZipFile(base, "w") as z:
            z.writestr("namma_space/namma.sh", "launcher")
            z.writestr("namma_space/input/capture_log.csv", "blank")
        field = self.root / "field"
        (field / "videos").mkdir(parents=True)
        survey = field / "measurements.json"
        survey.write_text('{"floor_names":{"GF":"Ground"}}')
        (field / "capture_log.csv").write_text("reviewed")
        for name in ("R01_GF_Lab.mp4", "R01_GF_Lab_poses.csv", "R01_GF_Lab_path.png", "takecheck.json"):
            (field / "videos" / name).touch()
        stray = field / "videos/R02_GF_Lab_marks.csv"
        stray.touch()
        with self.assertRaisesRegex(ValueError, "R02"):
            prepare(base, field, output)
        stray.unlink()
        with self.assertRaisesRegex(ValueError, "camera_height_cm"):
            prepare(base, field, output)
        self.assertFalse(output.exists())
        survey.write_text('{"floor_names":{"GF":"Ground"},"camera_height_cm":145}')
        (field / "videos/R01_GF_Lab_sections.csv").write_text("start_s,take\n0,R02_GF_A\n10,R03_GF_B\n")
        prepare(base, field, output)
        with zipfile.ZipFile(output) as z:
            self.assertCountEqual(z.namelist(), ["namma_space/namma.sh", "namma_space/input/measurements.json",
                                                   "namma_space/input/capture_log.csv",
                                                   "namma_space/input/videos/R01_GF_Lab.mp4",
                                                   "namma_space/input/videos/R01_GF_Lab_sections.csv",
                                                   "namma_space/input/videos/R01_GF_Lab_poses.csv"])
            self.assertEqual(z.read("namma_space/input/capture_log.csv"), b"reviewed")

    def test_early_feedback_for_incomplete_stair_survey(self):
        from survey import validate
        field = {"floor_names": {"GF": "Ground", "FF": "First"}, "camera_height_cm": 140}
        floors = ["floor1", "floor2"]
        with self.assertRaisesRegex(ValueError, "Ground and First"):
            validate(field, floors, packing=True)
        field["stairs"] = [{"between": "GF-FF", "riser_cm": [15.0], "steps": 21, "flights": [10, 10]}]
        with self.assertRaisesRegex(ValueError, "flight counts"):
            validate(field, floors, packing=True)
        field["stairs"][0]["flights"] = [10, 11]
        validate(field, floors, packing=True)
        field["people_present"] = "false"
        with self.assertRaisesRegex(ValueError, "people_present"):
            validate(field, floors, packing=True)

    def test_same_stair_direction_cannot_silently_reach_the_operator(self):
        field = self.root / "field"
        (field / "videos").mkdir(parents=True)
        (field / "measurements.json").write_text("{}")
        for name in ("R04_Stairs_GF-FF.mp4", "R07_StairsA_GF-1F.mov"):
            (field / "videos" / name).touch()
        with self.assertRaisesRegex(ValueError, "same stair direction"):
            prepare(self.root / "code.zip", field, self.root / "venue.zip")

    def test_missing_return_is_reported_for_the_right_staircase(self):
        from contextlib import redirect_stdout
        from io import StringIO

        survey = {"floor_names": {"B1": "Basement", "GF": "Lobby"},
                  "stairs": [{"between": "B1-GF", "staircase": tag} for tag in "AB"]}
        clips = {"stairs0-1": "R01", "stairs1-0": "R02", "stairsB0-1": "R03"}
        with redirect_stdout(StringIO()) as messages:
            review_stairs(survey, {"floor0", "floor1"}, clips)
        self.assertIn("Stairs B between Basement and Lobby: missing the descent", messages.getvalue())
        self.assertNotIn("Stairs A", messages.getvalue())
        with self.assertRaisesRegex(ValueError, "corridor or room"):
            review_stairs(survey, {"floor0"}, clips)

    def test_default_and_check(self):
        args = self.launch()
        self.assertTrue((self.root / "loaded").exists())
        self.assertIn("--publish-anyway", args)
        self.assertEqual(args[args.index("--cap-max") + 1], "400000")
        self.assertIn(str(self.root / "output/work/venue"), args)
        scenes = self.root / "output/site/scenes"
        self.assertEqual(json.loads((scenes / "index.json").read_text()), [{"id": "venue"}])
        self.assertFalse((scenes / "unrelated").exists())
        (self.root / "namma.sif").touch()
        args = self.launch("--check", expected=5)
        self.assertIn(str(self.root / "output/checks/venue"), args)
        self.assertNotIn("--publish-anyway", args)
        self.assertTrue((scenes / "venue/manifest.json").is_file())

    def test_optional_inputs(self):
        for file in ("plan file.json", "names file.txt"):
            (self.root.parent / file).touch()
        args = self.launch("--name", 'Main "Hall"', "--plan=plan file.json", "--names", "names file.txt",
                           "--detect-places", "--cap-max=500000", NAMMA_STRICT="1")
        self.assertIn('Main "Hall"', args)
        self.assertIn("--detect-places", args)
        self.assertIn(str(self.root.parent / "plan file.json"), args)
        self.assertIn(str(self.root.parent / "names file.txt"), args)
        self.assertNotIn("--publish-anyway", args)
        self.assertNotIn("--cap-max", args)

    def test_bad_input(self):
        for args in (("--id=../outside",), ("--id", "INDEX.JSON"), ("--name",), ("videos", "--check")):
            self.launch(*args, expected=2)
        self.assertFalse((self.root / "loaded").exists())

    def test_missing_export_keeps_previous_site(self):
        previous = self.root / "output/site/index.html"
        previous.parent.mkdir(parents=True)
        previous.write_text("previous build")
        (self.root / "missing-scene").touch()
        self.launch(expected=1)
        self.assertEqual(previous.read_text(), "previous build")

    def test_successful_rebuild_keeps_previous_pins(self):
        pins = self.root / "output/site/scenes/venue/pois.json"
        pins.parent.mkdir(parents=True)
        pins.write_text("checked entrances")
        args = self.launch("--budget-minutes", "180")
        self.assertEqual(args[args.index("--budget-minutes") + 1], "180")
        self.assertEqual((self.root / "output/site.previous/scenes/venue/pois.json").read_text(), "checked entrances")
        self.assertTrue((self.root / "output/site/scenes/venue/manifest.json").is_file())


if __name__ == "__main__":
    unittest.main()
