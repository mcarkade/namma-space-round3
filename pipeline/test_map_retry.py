"""Exercise the mapping runner without COLMAP. Run with python pipeline/test_map_retry.py."""
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run as R


def trial(codes, tries=3, anyway=False, resume=None, budget=None):
    """codes: the guard's exit code on each attempt (0 = clean). Returns (result or exit code, calls, w)."""
    w = resume or Path(tempfile.mkdtemp())
    scene = w / "sfm" / "scene"
    calls, codes = [], list(codes)
    first = max(1, len(R.previous_attempts(w)))

    def make_map(n):
        R.remove(scene)
        (scene / "images").mkdir(parents=True)
        (scene / "images" / "frame.jpg").write_text(str(n))
        (scene / "sparse").mkdir()
        for model in ["cameras.bin", "images.bin", "points3D.bin"]:
            (scene / "sparse" / model).write_text(str(n))
        (w / "sfm" / "train_list.txt").write_text("frame.jpg\n")
        R.write_json(w / "frames.json", {"frames": [{"name": "frame.jpg", "folder": "floor1"}]})
        R.write_json(w / "sfm" / "sfm_report.json", {"registered": 100 + n, "attempt": n, "training_images": 1,
                                                         "models": 1, "registered_fraction": 1.0, "unregistered": [], "minutes": 10})
        R.write_json(scene / "alignment.json", {"floors": [{"folder": "floor1"}, {"folder": "floor2"}]})

    def command(cmd, logfile):
        tool = Path(cmd[1]).stem
        n = first + calls.count(("sfm", False))
        if tool in ("sfm", "align", "scale"):
            calls.append((tool, "--reuse-matches" in cmd) if "--keep-anyway" not in cmd else ("scale anyway", False))
        if tool == "sfm":
            make_map(n + 1)
        if codes and tool == codes[0]:
            raise SystemExit(1)
        elif tool == "scale":
            if codes and codes[0] == 3:
                codes.pop(0)
                raise SystemExit(3)
            if codes and codes[0] == "poor":
                codes.pop(0)
                file = w / "sfm" / "sfm_report.json"
                R.write_json(file, dict(R.read_json(file), registered_fraction=0.43, registered=43))
            if codes and codes[0] in ("lost_branch", "partial_branch"):
                hall, branch = (1200, 1) if codes.pop(0) == "lost_branch" else (1150, 48)
                frames = [{"name": str(i), "folder": "floor1", "clip": 1 if i < 1200 else 2}
                          for i in range(1260)]
                R.write_json(w / "frames.json", {"frames": frames})
                file = w / "sfm" / "sfm_report.json"
                lost = frames[hall:1200] + frames[1200 + branch:]
                R.write_json(file, dict(R.read_json(file), registered_fraction=(hall + branch) / len(frames),
                                        registered=hall + branch, unregistered=[f["name"] for f in lost]))
            if codes and codes[0] == "partial":
                codes.pop(0)
                R.write_json(scene / "alignment.json", {"floors": [{"folder": "floor1"}]})
            if codes and codes[0] == R.NO_GEOMETRY:
                raise SystemExit(codes.pop(0))
            R.write_json(scene / "scale.json", {"attempt": n, "floors_disagree_pct": 13 if "--keep-anyway" in cmd else None})
        elif tool in R.PATH_REPORTS:
            if tool == "foldcheck":
                command.current = codes.pop(0) if codes else 0
            code = command.current
            if code == "both":
                code = 4 if tool == "foldcheck" else 8
            problem = [{"metres": 43.8 if n == 2 else 1.2}] if tool == "foldcheck" and code == 4 else []
            stair = [{"result": "apart", "apart_m": 1.17}] if tool == "staircheck" and code == 8 else []
            R.write_json(w / R.PATH_REPORTS[tool], {"attempt": n, "problems": problem, "staircases": stair,
                                                   "warnings": [], "takes": []})
            if (tool == "foldcheck" and code in (1, 4)) or (tool == "staircheck" and code == 8):
                raise SystemExit(code)

    if not resume:
        make_map(1)
    args = SimpleNamespace(work=w, settings={}, check=False, redo=None, map_tries=tries, ran=False, publish_anyway=anyway)
    args.floors = ["floor1", "floor2"]
    args.started = R.time.monotonic()
    args.budget_minutes = budget
    R.NOTES.clear()
    with patch.object(R, "run", command):
        try:
            return R.map_until_clean(args, w, ["sfm", "--reuse-matches"], ["align"], ["scale"], w / "frames.json"), calls, w
        except SystemExit as e:
            return e.code, calls, w


def main():
    tries, calls, w = trial([0])
    assert tries == [{"attempt": 1, "how": "first mapping", "rejected": None}] and calls == [("scale", False)], (tries, calls)

    tries, calls, w = trial([4, 0])
    assert [t["rejected"] for t in tries] == [R.MAP_REJECTED[4], None], tries
    assert calls == [("scale", False), ("sfm", False), ("align", False), ("scale", False)], calls
    assert (w / "map_attempts" / "1" / "path_check.json").exists()

    code, calls, w = trial([4, 3, 4])
    assert code == 4, code
    assert [c for c in calls if c[0] == "sfm"] == [("sfm", False), ("sfm", False)], calls
    assert [t["exit"] for t in json.loads((w / "map_attempts.json").read_text())] == [4, 3, 4]

    # A staircase built twice (staircheck.py) is mapped again like a jump, and its report is kept.
    tries, calls, w = trial([8, 0])
    assert [t["exit"] for t in tries if t["rejected"]] == [8] and tries[-1]["rejected"] is None, tries
    assert calls == [("scale", False), ("sfm", False), ("align", False), ("scale", False)], calls
    assert (w / "map_attempts" / "1" / "stair_check.json").exists()
    code, _, _ = trial([8, 4, 8])
    assert code == 8, code

    code, calls, _ = trial([1])   # any other failure is not a mapping problem: no retry
    assert code == 1 and calls == [("scale", False)], (code, calls)

    code, calls, _ = trial([4], tries=1)
    assert code == 4 and len(calls) == 1

    # A fold can place more frames than a less damaged map. Keep the selected poses and their own reports.
    for last in [4, "sfm", "align", "scale"]:
        tries, calls, w = trial([8, 4, last], anyway=True)
        assert isinstance(tries, list), tries
        assert (w / "sfm/scene/images/frame.jpg").read_text() == "1", tries
        assert all(R.read_json(w / name)["attempt"] == 1 for name in
                   ("sfm/sfm_report.json", "sfm/scene/scale.json", "stair_check.json", "path_check.json"))
        assert [t["attempt"] for t in tries] == [1, 2, 3]
        assert R.read_json(w / "map_attempts.json") == tries
        assert R.read_json(w / "resume.json")["redo"] == "train"
        assert R.chosen_map(tries)["attempt"] == 1 and R.complete_map(w)
        resumed, calls, _ = trial([], anyway=True, resume=w)
        assert resumed == tries and not calls
    tries, _, w = trial([8, 4], tries=2, anyway=True)
    assert R.chosen_map(tries)["attempt"] == 1
    tries, calls, w = trial([0], anyway=True, resume=w)
    assert calls.count(("sfm", False)) == 1 and R.chosen_map(tries)["attempt"] == 3
    assert not list(w.glob("map_attempts/*/saved/scene"))
    (w / "arcore_check.json").unlink()
    resumed, calls, _ = trial([0], anyway=True, resume=w)
    assert resumed == tries and not calls and (w / "arcore_check.json").exists()
    (w / "map_attempts.json").write_text("[")
    tries, calls, _ = trial([0], anyway=True, resume=w)
    assert not calls and R.chosen_map(tries)["rejected"] is None
    (w / "sfm/scene/images/frame.jpg").unlink()
    assert not R.complete_map(w)
    tries, calls, _ = trial([4, 4, 4], anyway=True)
    assert [t["exit"] for t in tries] == [4, 4, 4], tries
    tries, calls, _ = trial([4, 4, 3], anyway=True)
    assert [t["exit"] for t in tries] == [4, 4, 3], tries
    assert calls[-1] == ("scale anyway", False), calls
    tries, _, _ = trial([4, 8, 8], anyway=True)
    assert [t["exit"] for t in tries] == [4, 8, 8], tries
    tries, _, _ = trial([4, 8, 3, 8], anyway=True)   # floors disagree, and once scaled the stairs are doubled too
    assert tries[-1]["exit"] == 3 and tries[-1]["path_problem"] == R.MAP_REJECTED[8], tries
    tries, _, w = trial(["both", 4, "partial", 0], anyway=True)
    assert tries[0]["failed_checks"] == 2 and R.MAP_REJECTED[8] in tries[0]["path_problem"]
    assert tries[2]["missing_floors"] == ["floor2"]
    assert R.chosen_map(tries)["attempt"] == 2 and (w / "sfm/scene/images/frame.jpg").read_text() == "2"
    tries, _, w = trial([8, "sfm"], anyway=True)
    assert R.chosen_map(tries)["attempt"] == 1
    assert trial([], resume=w, anyway=True)[0] == tries
    tries, _, w = trial([0], tries=4, resume=w, anyway=True)
    assert R.chosen_map(tries)["attempt"] == 3
    for name in R.PATH_REPORTS.values():
        (w / name).unlink()
    resumed, calls, _ = trial([0], resume=w, anyway=True)
    assert resumed == tries and not calls and all((w / name).exists() for name in R.PATH_REPORTS.values())
    R.write_json(w / "arcore_check.json", {})
    resumed, calls, _ = trial([0], resume=w, anyway=True)
    assert not calls and "takes" in R.read_json(w / "arcore_check.json")
    tries, _, w = trial([8, R.NO_GEOMETRY, R.NO_GEOMETRY], anyway=True)
    assert R.chosen_map(tries)["attempt"] == 1 and R.complete_map(w)
    (w / "arcore_check.json").write_text("{}")
    checked, calls, w = trial([8], resume=w, anyway=True)
    assert not calls and R.chosen_map(checked)["attempt"] == 1 and len(checked) == 3
    assert "takes" in R.read_json(w / "arcore_check.json")
    R.move_map(w, R.chosen_map(checked))
    (w / "map_attempts.json").write_text("[")
    (w / "map_attempts/1/arcore_check.json").write_text("{")
    R.recover_map(w)
    checked, calls, _ = trial([8], resume=w, anyway=True)
    assert len(checked) == 3 and R.chosen_map(checked)["attempt"] == 1 and not calls
    assert R.read_json(w / "sfm/sfm_report.json")["registered"] == 101
    assert (w / "sfm/scene/images/frame.jpg").read_text() == "1"
    tries, _, w = trial([0], anyway=True)
    R.write_json(w / "sfm/scene/alignment.json", {"floors": [{"folder": "floor1"}]})
    renewed, calls, _ = trial([0, 0], resume=w, anyway=True)
    assert renewed[0]["missing_floors"] == ["floor2"] and R.chosen_map(renewed)["attempt"] == 2
    tries, calls, w = trial(["poor", 0, 0], anyway=True)
    assert R.chosen_map(tries)["attempt"] == 2 and "43.0%" in tries[0]["coverage"][0]
    # A long hall walk can hide a nearly missing outer passage even at 95% overall.
    tries, _, w = trial(["lost_branch", 0, 0], anyway=True)
    assert R.chosen_map(tries)["attempt"] == 2 and "clip 2: placed 1 of 60" in tries[0]["coverage"][0]
    tries, _, w = trial(["lost_branch", 0], anyway=True, budget=95)
    assert len(tries) == 1 and tries[0]["time_limited"] and R.complete_map(w)
    tries, _, w = trial(["partial_branch", 0, "lost_branch", 0], tries=2, anyway=True)
    assert R.chosen_map(tries)["attempt"] == 1 and "48 of 60" in R.placement_problems(w)[0]
    tries, calls, w = trial([8, 0], anyway=True, budget=95)
    assert len(tries) == 1 and tries[0]["time_limited"] and not any(t == "sfm" for t, _ in calls)
    assert trial([], anyway=True, resume=w, budget=95)[0] == tries
    tries, calls, w = trial([8, 0], anyway=True, budget=110)
    assert R.chosen_map(tries)["attempt"] == 2
    tries, _, w = trial([R.NO_GEOMETRY, 0], anyway=True, budget=1)
    assert R.chosen_map(tries)["attempt"] == 2
    code, _, _ = trial([R.NO_GEOMETRY] * 3, anyway=True)
    assert code == R.NO_GEOMETRY
    code, _, _ = trial([4, 4, 3])   # without it (NAMMA_STRICT=1) the build stops
    assert code == 3, code
    print("map retry: all checks passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root, patch.object(tempfile, "tempdir", root):
        main()
