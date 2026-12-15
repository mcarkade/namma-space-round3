"""The gates in run.py: frames placed before training, then the finished scene's walk and tape checks
before publishing, and publishing that keeps the authored places.  python pipeline/test_gates.py"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run as R


def run_dir(placed, models=1):
    """placed: {folder: (placed, frames)}"""
    w = Path(tempfile.mkdtemp())
    frames, lost = [], []
    for folder, (ok, n) in placed.items():
        for i in range(n):
            name = f"{folder}_{i:04d}.jpg"
            frames.append({"name": name, "folder": folder})
            if i >= ok:
                lost.append(name)
    (w / "sfm").mkdir()
    (w / "frames.json").write_text(json.dumps({"frames": frames}))
    (w / "sfm" / "sfm_report.json").write_text(json.dumps(
        {"unregistered": lost, "registered_fraction": 1 - len(lost) / len(frames), "models": models}))
    return w


def main():
    from checks import length_floors
    names = {2: "First floor", 3: "Second floor", 4: "Third floor"}
    assert length_floors("FF and SF", names) == {2, 3}
    assert length_floors("Third floor", names) == {4}
    assert length_floors(["TF", "unknown"], names) == {4}
    assert length_floors(None, names) == set(names)

    # The hostel map: 97.8% placed, floor3 at 95.7%: passes.
    assert R.placement_problems(run_dir({"floor2": (2489, 2509), "floor3": (2981, 3115), "stairs2-3": (148, 148)})) == []
    # A whole stretch lost on one floor fails even though the total clears 95%.
    p = R.placement_problems(run_dir({"floor2": (2509, 2509), "floor3": (3115, 3115), "stairs2-3": (100, 148)}))
    assert len(p) == 1 and p[0].startswith("stairs2-3"), p
    p = R.placement_problems(run_dir({"floor2": (90, 100)}, models=2))
    assert any("pieces" in x for x in p) and any("90.0%" in x for x in p), p

    # A continuous file can revisit the same floor. Check the two sections independently.
    w = run_dir({"floor4": (109, 120)})
    frames = R.read_json(w / "frames.json")
    for i, frame in enumerate(frames["frames"]):
        frame.update(clip=1, take="R01_TF_Walk" if i < 100 else "R05_TF_Walk")
    R.write_json(w / "frames.json", frames)
    counts = R.take_coverage(frames, R.read_json(w / "sfm/sfm_report.json"))
    assert [(c["placed"], c["of"]) for c in counts] == [(100, 100), (9, 20)]
    assert any("R05_TF_Walk" in p for p in R.placement_problems(w))
    labels = R.level_names({"floor_names": {"TF": "Auditorium level", "SF": "Lobby"}})
    assert R.walk_label("floor4", labels) == "Auditorium level"
    assert R.walk_label("stairsB4-3", labels) == "Stairs B, Auditorium level to Lobby"

    path = {"points": 100, "reached": 100, "fraction": 1.0, "missed": []}
    landing = {"what": "landing above Ground", "error_pct": 3.1}
    width = {"what": "corridor width, Ground", "error_pct": -25.0}   # approximate tape: reported, not a gate
    assert R.acceptance_problems({"filmed_path": path}, [landing, width]) == []
    p = R.acceptance_problems({"filmed_path": {**path, "reached": 90, "fraction": 0.9, "missed": [[1, 2, 3]]}}, [])
    assert len(p) == 1 and "90.0%" in p[0], p
    p = R.acceptance_problems({"filmed_path": path}, [{**landing, "error_pct": -12.5}])
    assert len(p) == 1 and "-12.5%" in p[0], p
    # Directions that disagree (a pause on a tread) are reported, not a gate.
    assert R.acceptance_problems({"filmed_path": path}, [{**landing, "error_pct": 64.3, "gate": False}]) == []
    assert R.acceptance_problems({}, []) == ["the walkcheck found no filmed path (tour.json) to check"]
    # A broken second staircase is a problem even when the floors connect through the first.
    stairs = [{"take": 3, "from": "Ground", "to": "First", "start": [0, 1.5, 0], "end": [4, 4.5, 2], "connected": True},
              {"take": 7, "from": "Ground", "to": "First", "start": [20, 1.5, 0], "end": [24, 4.5, 2], "connected": False}]
    p = R.acceptance_problems({"filmed_path": path, "stairs_takes": stairs}, [])
    assert len(p) == 1 and p[0].startswith("take 7"), p

    # A floor whose training fails is trained once more with half the Gaussians and half-size images.
    assert R.lighter(["--steps", 30000, "--cap-max", 1500000, "--data-factor", 1, "--grid"]) == \
        ["--steps", 30000, "--cap-max", 750000, "--data-factor", 2, "--grid"]

    # A new render of the same map keeps the reviewed doors.
    root = Path(tempfile.mkdtemp())
    staged, out = root / "stage" / "home", root / "scenes" / "home"
    staged.mkdir(parents=True)
    out.mkdir(parents=True)
    for folder in (staged, out):
        (folder / "manifest.json").write_text('{"gridId":"first"}')
    for name in ("storey1.spz", "nav.bin"):
        (staged / name).write_text("new " + name)
    for name in ("storey1.spz", "storey2.spz", "pois.json"):
        (out / name).write_text("old " + name)
    (out.parent / "index.json").write_text(json.dumps([{"id": "lab", "name": "Lab"}, {"id": "home", "name": "Old"}]))
    assert R.publish(staged, out, "home", "Home", root) is None
    assert sorted(f.name for f in out.iterdir()) == ["manifest.json", "nav.bin", "pois.json", "storey1.spz"]
    assert (out / "storey1.spz").read_text() == "new storey1.spz" and (out / "pois.json").read_text() == "old pois.json"
    assert json.loads((out.parent / "index.json").read_text()) == [{"id": "home", "name": "Home"}, {"id": "lab", "name": "Lab"}]
    # After rebuilding geometry under the same name, old pins and plan coordinates are recoverable but offline.
    (out / "plan_fit.json").write_text("old plan")
    (staged / "manifest.json").write_text('{"gridId":"second"}')
    previous = R.publish(staged, out, "home", "Home", root)
    assert previous.parent == root and (previous / "pois.json").read_text() == "old pois.json"
    assert (previous / "plan_fit.json").read_text() == "old plan"
    assert not (out / "pois.json").exists() and not (out / "plan_fit.json").exists()
    print("gates: all checks passed")


if __name__ == "__main__":
    main()
