"""Recovery from a partial map or interrupted build, without CUDA or a venue capture."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pycolmap

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run
import sfm
import storeys
from common import read_json, write_json
from ply import read_vertices, write_vertices


class Recovery(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.w = Path(scratch.name)
        self.video = self.w / "R01_GF_Lab.mp4"
        self.video.touch()
        self.meas = self.w / "measurements.json"
        write_json(self.meas, {"floor_names": {"GF": "Ground"}, "camera_height_cm": 135})
        self.published = self.w / "viewer/public/scenes/lab"
        self.calls = []
        self.interrupted = False
        self.mask_failure = False
        self.people_frames = 0

    def build(self, *extra):
        args = ["run.py", str(self.video), "--id", "lab", "--work", str(self.w),
                "--measurements", str(self.meas), *extra]
        with patch.object(sys, "argv", args), patch.object(run, "REPO", self.w), \
                patch.object(run, "run", self.command), patch.object(run, "hardware", return_value={}), \
                patch.object(run, "walkcheck", side_effect=SystemExit("walkcheck failed")):
            run.main()
        return read_json(self.w / "report.json")

    def command(self, cmd, logfile):
        w = self.w
        stage = Path(cmd[1]).stem
        self.calls.append(stage)
        if stage == "frames":
            write_json(w / "frames.json", {"videos": run.video_inputs([self.video]), "fps": 6, "width": 1920,
                                           "dense": [], "frames": [{"name": "one", "folder": "floor1"}]})
        elif stage == "people":
            masks = Path(cmd[cmd.index("--out") + 1])
            masks.mkdir(exist_ok=True)
            if self.mask_failure:
                raise SystemExit(1)
            write_json(masks / "people.json", {"frames": 1, "frames_with_people": self.people_frames})
        elif stage == "sfm":
            self.sfm_command = cmd
            self.assertEqual("--masks" in cmd, bool(self.people_frames))
            (w / "sfm/scene").mkdir(parents=True, exist_ok=True)
            write_json(w / "sfm/sfm_report.json", {"unregistered": [], "registered_fraction": 1,
                                                  "registered": 1, "images": 1, "models": 1})
        elif stage == "align":
            write_json(w / "sfm/scene/alignment.json", {"floors": [{"folder": "floor1"}]})
        elif stage == "scale":
            write_json(w / "sfm/scene/scale.json", {})
        elif stage in run.PATH_REPORTS:
            write_json(w / run.PATH_REPORTS[stage], {key: [] for key in run.PATH_FIELDS[stage]})
        elif stage == "storeys":
            if cmd[2] == "split":
                (w / "storey1/scene").mkdir(parents=True, exist_ok=True)
            elif cmd[2] == "merge":
                (w / "train").mkdir(exist_ok=True)
                (w / "train/point_cloud.ply").touch()
                write_json(w / "train/metrics.json", {"storeys": {"1": {"neutral": None}}})
            else:
                raise SystemExit(1)
        elif stage == "train":
            out = w / "storey1/train"
            out.mkdir(exist_ok=True)
            (out / "point_cloud.ply").touch()
            raise SystemExit(1)  # the PLY was written atomically, then scoring failed
        elif stage == "nav":
            (w / "nav").mkdir(exist_ok=True)
            write_json(w / "nav/nav.json", {})
        elif stage == "export":
            staged = w / "stage/public/scenes/lab"
            staged.mkdir(parents=True, exist_ok=True)
            write_json(staged / "manifest.json", {"floors": [{"name": "Ground", "code": "GF"}]})
            if self.interrupted:
                raise SystemExit(1)
            write_json(staged / "tour.json", {})
        elif stage == "checks":
            raise SystemExit(1)

    def test_publish_with_unavailable_scores_and_checks(self):
        report = self.build("--publish-anyway")
        self.assertTrue((self.published / "manifest.json").exists())
        self.assertTrue(report["published"])
        self.assertEqual(self.calls.count("train"), 1)
        self.assertIsNone(report["held_out"]["storey1"])
        for reason in ("walkcheck", "tape", "storey1"):
            self.assertTrue(any(reason in p.lower() for p in report["problems"]), report["problems"])
        self.calls.clear()
        with self.assertRaises(SystemExit) as stopped:
            self.build()
        self.assertEqual(stopped.exception.code, 7)
        self.assertFalse(read_json(self.w / "report.json")["published"])
        self.assertNotIn("train", self.calls)

    def test_kept_map_reports_the_actual_jump_and_a_clean_retry_clears_it(self):
        command = self.command

        def folded(cmd, logfile):
            command(cmd, logfile)
            if Path(cmd[1]).stem == "foldcheck":
                jump = dict(video=self.video.name, kind="jump", from_s=128.8, to_s=128.9, metres=45.14)
                write_json(self.w / "path_check.json", {"problems": [jump]})
                raise SystemExit(4)

        with patch.object(self, "command", folded):
            report = self.build("--publish-anyway", "--map-tries", "1")
        self.assertTrue(report["published"])
        self.assertTrue(any("R01_GF_Lab.mp4" in p and "2:08.8" in p and "45.14 m" in p
                            for p in report["problems"]), report["problems"])
        clean = self.build("--publish-anyway", "--redo", "sfm")
        self.assertFalse(any("45.14 m" in p for p in clean["problems"]))

    def test_quality_options_reuse_only_the_unaffected_stages(self):
        opts = ["--publish-anyway", "--train-every", "1", "--schedule-steps", "45000"]
        self.build(*opts)
        self.calls.clear()
        self.build(*opts, "--max-spz-mb", "95")
        self.assertEqual(self.calls, ["export", "checks"])
        self.calls.clear()
        self.build(*opts)
        self.assertNotIn("train", self.calls)
        self.calls.clear()
        self.build("--publish-anyway", "--train-every", "1")
        self.assertIn("train", self.calls)
        self.assertNotIn("sfm", self.calls)
        self.calls.clear()
        self.build("--publish-anyway")
        self.assertIn("sfm", self.calls)
        self.assertNotIn("frames", self.calls)

    def test_changing_lens_assignment_invalidates_matches_but_keeps_frames(self):
        self.build("--publish-anyway")
        opts = ["--publish-anyway", "--reuse-matches"]
        self.calls.clear()
        self.build(*opts, "--camera-groups", "2")
        self.assertNotIn("frames", self.calls)
        self.assertIn("sfm", self.calls)
        self.assertEqual(self.sfm_command[self.sfm_command.index("--camera-groups") + 1], "2")
        self.assertNotIn("--reuse-matches", self.sfm_command)
        self.build(*opts, "--camera-groups", "2", "--redo", "sfm")
        self.assertIn("--reuse-matches", self.sfm_command)
        self.build(*opts)
        self.assertNotIn("--camera-groups", self.sfm_command)
        self.assertNotIn("--reuse-matches", self.sfm_command)

    def test_changed_inputs_override_later_redo(self):
        self.build("--publish-anyway")
        self.calls.clear()
        self.build("--publish-anyway", "--steps", "6000")
        self.assertIn("train", self.calls)
        self.assertNotIn("sfm", self.calls)
        self.calls.clear()
        self.video.write_bytes(b"retake")
        self.build("--publish-anyway", "--redo", "export")
        self.assertIn("frames", self.calls)

    def test_reviewed_section_times_invalidate_old_frame_assignments(self):
        path = self.w / "R01_GF_Lab_sections.csv"
        path.write_text("start_s,take\n0,R02_GF_Corridor\n30,R03_GF_Lab\n")
        self.build("--publish-anyway")
        self.calls.clear()
        self.build("--publish-anyway")
        self.assertNotIn("frames", self.calls)
        path.write_text("start_s,take\n0,R02_GF_Corridor\n35,R03_GF_Lab\n")
        self.build("--publish-anyway")
        self.assertIn("frames", self.calls)

    def test_interrupted_export_resumes_without_training(self):
        self.interrupted = True
        with self.assertRaises(SystemExit):
            self.build("--publish-anyway")
        self.interrupted = False
        self.assertNotIn("people", self.calls)
        self.calls.clear()
        report = self.build("--publish-anyway")
        self.assertEqual(self.calls, ["export", "checks"])
        self.assertTrue((self.published / "tour.json").is_file())
        self.assertIn("train", report["minutes"])
        self.assertEqual(read_json(self.w / "stage/public/scenes/index.json"), [{"id": "lab", "name": "lab"}])

    def test_failed_masks_stay_reported_until_remapping(self):
        write_json(self.meas, {**read_json(self.meas), "people_present": True})
        self.mask_failure = True
        first = self.build("--publish-anyway")
        self.assertTrue(first["published"])
        self.assertEqual(first["people_masking"]["status"], "unavailable")
        self.assertTrue(any("People" in p for p in first["problems"]))
        self.mask_failure = False
        self.calls.clear()
        resumed = self.build("--publish-anyway", "--redo", "export")
        self.assertEqual(self.calls, ["export", "checks"])
        self.assertTrue(any("People" in p for p in resumed["problems"]))
        rebuilt = self.build("--publish-anyway", "--redo", "sfm")
        self.assertIn("people", self.calls)
        self.assertFalse(any("People" in p for p in rebuilt["problems"]))
        self.calls.clear()
        self.build("--publish-anyway", "--no-people")
        self.assertNotIn("people", self.calls)
        self.assertIn("sfm", self.calls)

    def test_empty_capture_skips_masks_and_an_explicit_override_rebuilds(self):
        survey = read_json(self.meas)
        write_json(self.meas, {**survey, "people_present": False})
        first = self.build("--publish-anyway")
        self.assertNotIn("people", self.calls)
        self.assertEqual(first["people_masking"]["status"], "off")
        self.calls.clear()
        again = self.build("--publish-anyway", "--people")
        self.assertIn("people", self.calls)
        self.assertIn("sfm", self.calls)
        self.assertEqual(again["people_masking"]["frames_with_people"], 0)
        self.calls.clear()
        self.build("--publish-anyway")
        self.assertNotIn("people", self.calls)
        self.assertIn("sfm", self.calls)

    def test_survey_enables_masking_for_detected_people(self):
        write_json(self.meas, {**read_json(self.meas), "people_present": True})
        self.people_frames = 1
        result = self.build("--publish-anyway")
        self.assertEqual(result["people_masking"]["status"], "applied")
        self.assertEqual(result["people_masking"]["frames_with_people"], 1)
        self.people_frames = 0
        self.calls.clear()
        self.assertEqual(self.build("--publish-anyway", "--no-people")["people_masking"]["status"], "off")
        self.assertNotIn("people", self.calls)
        self.assertIn("sfm", self.calls)

    def test_unresolved_first_solve_retries_only_geometry_errors(self):
        command = self.command
        for failing in ("sfm", "align", "scale"):
            with self.subTest(stage=failing):
                failed = []
                def first_pass(cmd, logfile):
                    if Path(cmd[1]).stem == failing and not failed:
                        failed.append(failing)
                        raise SystemExit(run.NO_GEOMETRY)
                    command(cmd, logfile)
                with patch.object(self, "command", first_pass):
                    report = self.build("--publish-anyway", "--redo", "sfm")
                self.assertEqual(report["selected_map_attempt"], 2)
                self.assertEqual(report["map_attempts"][0]["exit"], run.NO_GEOMETRY)
                self.assertTrue(report["published"])

    def test_survey_place_names_do_not_restart_reconstruction(self):
        self.build("--publish-anyway")
        self.calls.clear()
        survey = read_json(self.meas)
        survey["place_names"] = {"GF": ["Lab"]}
        write_json(self.meas, survey)
        self.build("--publish-anyway")
        self.assertEqual(self.calls, ["checks"])
        self.assertEqual(read_json(self.published / "place_names.json"), [{"floor": 0, "name": "Lab"}])

    def test_disconnected_floor_is_excluded_from_training(self):
        write_json(self.w / "frames.json", {"frames": [{"name": "a", "folder": "floor1"},
                                                       {"name": "b", "folder": "floor2"}]})
        sparse = self.w / "sfm/scene/sparse"
        sparse.mkdir(parents=True)
        pycolmap.Reconstruction().write(sparse)
        write_json(self.w / "sfm/scene/alignment.json", {"floors": [{"folder": "floor2", "y": 0}]})
        self.assertEqual(storeys.walk(self.w)[0], {2: ["b"]})
        train = self.w / "storey2/train"
        train.mkdir(parents=True)
        points = np.zeros(2, dtype=[(k, "<f4") for k in "xyz"])
        write_vertices(train / "point_cloud.ply", points)
        storeys.merge(self.w)
        np.testing.assert_array_equal(read_vertices(self.w / "train/point_cloud.ply"), points)
        self.assertIsNone(read_json(self.w / "train/metrics.json")["storeys"]["2"]["neutral"])

    def test_one_mapper_fails_but_another_finishes(self):
        args = SimpleNamespace(images=self.w, frames_json=self.w / "frames.json", map_every=1)
        write_json(args.frames_json, {"frames": [{"name": "a", "folder": "floor1"},
                                                {"name": "b", "folder": "floor2"}]})

        def colmap(cmd, log):
            if "storey1" in log.name:
                raise SystemExit(1)
            out = cmd[cmd.index("--output_path") + 1]
            if cmd[1] == "mapper":
                out = out / "0"
                out.mkdir()
            pycolmap.Reconstruction().write(out)

        problems = []
        sparse = self.w / "sparse"
        sparse.mkdir()
        (self.w / "db").touch()
        with patch.object(sfm, "run", colmap), patch("sqlite3.connect"):
            sfm.storey_mapping("colmap", self.w / "db", args, ["a", "b"], self.w, self.w / "log", sparse, problems)
        self.assertIn("floor1", problems[0])
        self.assertTrue((sparse / "0/images.bin").is_file())

    def test_merged_evaluation_uses_the_same_unmasked_views(self):
        settings = storeys.evaluation_args({"data_factor": 1}, self.w)
        self.assertEqual((settings.holdout_gap, settings.train_stride), (0, 1))
        settings = storeys.evaluation_args({"data_factor": 2, "holdout_gap": 4, "train_stride": 3}, self.w)
        self.assertEqual((settings.data_factor, settings.holdout_gap, settings.train_stride), (2, 4, 3))
        views = [{"name": "a", "neutral": {"psnr": 22}}, {"name": "b", "skipped": "all pixels masked"}]
        folders = {"a": "floor1", "b": "stairs1-2"}
        rows = storeys.compare_views(views, views, folders)
        self.assertEqual(rows, {"floor1": {"views": 1, "storey_psnr": 22, "merged_psnr": 22, "clean": True}})
        with self.assertRaisesRegex(ValueError, "Held-out views differ"):
            storeys.compare_views(views, views[::-1], folders)


if __name__ == "__main__":
    unittest.main()
