"""Take names the pipeline can place, and stairs takes that go one way only.  python pipeline/test_takecheck.py"""
import csv
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import frames
import takecheck
import video_probe
from common import ffmpeg
from ingest import room_and_floor, stock_walk
from takecheck import duplicate_stairs, name_problem, stairs_problems

ramp = lambda a, b, n=200: np.linspace(a, b, n)

assert name_problem("R01_FF_Corridor") is None
assert name_problem("R03_Stairs_FF-SF") is None
assert name_problem("R04_Stairs_SF-FF_2") is None
assert name_problem("R05_StairsA_FF-SF") is None
assert name_problem("R06_Stairsb_SF-FF_2") is None
assert name_problem("R07_StairsC_B2-B1") is None
assert name_problem("corridor_take2") and name_problem("R03_Stairs_FF")
assert name_problem("R06_StairsBC_FF-SF")
assert name_problem("R08_Stairs_GF-SF") and name_problem("R09_StairsB_FF-1F")  # skips a floor; same floor twice
assert duplicate_stairs(["R05_StairsB_FF-SF", "R06_Stairsb_1F-SF_retake", "R07_StairsB_SF-FF"]) == {
    "R06_Stairsb_1F-SF_retake": "same staircase and direction as R05_StairsB_FF-SF: keep one of the two takes"}

assert stairs_problems("R03_Stairs_FF-SF", ramp(0, 3.0)) == []
assert stairs_problems("R04_Stairs_SF-FF", ramp(0, -3.0)) == []
assert stairs_problems("R06_StairsB_SF-FF", ramp(0, -3.0)) == []
assert "swap" in stairs_problems("R05_StairsB_FF-SF", ramp(0, -3.0))[0]
assert stairs_problems("R01_FF_Corridor", np.r_[ramp(0, 3), ramp(3, 0)]) == []  # floors are not stairs takes

up_and_back = stairs_problems("R03_Stairs_FF-SF", np.r_[ramp(0, 3), ramp(3, 0)])
assert up_and_back and "own take" in up_and_back[0], up_and_back
wrong_way = stairs_problems("R03_Stairs_FF-SF", ramp(0, -3.0))
assert wrong_way and "swap" in wrong_way[0], wrong_way
overshoot = stairs_problems("R03_Stairs_FF-SF", np.r_[ramp(0, 4.5), ramp(4.5, 3.0)])
assert overshoot and "turns back" in overshoot[0], overshoot
assert stairs_problems("R03_Stairs_FF-SF", np.r_[ramp(0, 3.2), ramp(3.2, 3.0)]) == []  # a small dip at the top is fine

assert room_and_floor("R03_Stairs_FF-SF") == room_and_floor("R03_StairsA_FF-SF") == ("Staircase", "First to Second")
assert room_and_floor("R06_Stairsb_SF-FF_2") == ("Staircase B", "Second to First")

with TemporaryDirectory() as tmp:
    root, field = Path(tmp), Path(tmp) / "field"
    for i in range(5):
        (root / f"VID_{i}.mp4").write_bytes(bytes([i]))
    answers = ["0, lobby", "0 2", "0 1", "1", "1 0", "skip", "145", "", "Lobby level", "Entrance, Café",
               "", "Office", "9 10", "15 15.2"]
    with patch("builtins.input", side_effect=answers):
        stock_walk(root, field, guide=True)
    meas = json.loads((field / "measurements.json").read_text(encoding="utf-8"))
    assert meas["people_present"] is False and meas["floor_names"]["GF"] == "Lobby level"
    assert meas["place_names"]["GF"] == ["Entrance", "Café"]
    assert meas["stairs"] == [{"between": "GF-FF", "staircase": "A", "steps": 19, "flights": [9, 10], "riser_cm": [15, 15.2]}]
    with patch("builtins.input", side_effect=[""] * 6 + ["y"] + [""] * 6):
        stock_walk(root, field, guide=True)
    assert json.loads((field / "measurements.json").read_text(encoding="utf-8")) == {**meas, "people_present": True}

with TemporaryDirectory() as tmp:
    root = Path(tmp)
    field = root / "field"
    for i in (1, 2, 3, 5, 10):
        (root / f"clip {i}.MP4").write_bytes(bytes([i]))
    stock_walk(root, field)
    walk = field / "walk.csv"
    with walk.open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert rows[-1]["video"] == "clip 10.MP4"
    for row, departure, arrival in zip(rows, ("0", "0", "1", "skip", "FF"), ("", "1", "", "", "GF")):
        row.update(floor=departure, to_floor=arrival, staircase="B" if arrival else "")
    rows[0]["end_marker"] = "Reception"
    with walk.open("w", newline="") as f:
        writer = csv.DictWriter(f, rows[0])
        writer.writeheader()
        writer.writerows(rows)
    stock_walk(root, field)
    assert len(list((field / "videos").iterdir())) == 4
    assert (field / "videos/R05_StairsB_FF-GF.MP4").read_bytes() == bytes([10])
    survey = field / "measurements.json"
    assert json.loads(survey.read_text())["stairs"] == [
        {"between": "GF-FF", "staircase": "B", "riser_cm": [None], "steps": None}]
    with (field / "capture_log.csv").open() as f:
        assert next(csv.DictReader(f))["end_marker"] == "Reception"
    survey.write_text('{"camera_height_cm": 150}')
    stock_walk(root, field)
    assert json.loads(survey.read_text()) == {"camera_height_cm": 150}
    (root / "clip 2.MP4").write_bytes(b"replacement")
    try:
        stock_walk(root, field)
    except SystemExit as e:
        assert "copy differs" in str(e)
    else:
        raise AssertionError("Existing take must survive a changed source")
    assert (field / "videos/R02_StairsB_GF-FF.MP4").read_bytes() == bytes([2])

with TemporaryDirectory() as tmp:
    root = Path(tmp)
    plain, a, b, b_reverse, b_retake = [
        root / f"{stem}.mp4" for stem in (
            "R03_Stairs_FF-SF", "R04_StairsA_FF-SF", "R05_StairsB_FF-SF",
            "R06_StairsB_SF-FF", "R07_Stairsb_FF-SF_retake",
        )
    ]
    for path in (plain, a, b, b_reverse, b_retake):
        path.touch()

    def extract(*files):
        with patch.object(sys, "argv", ["frames.py", *map(str, files), "--out", str(root / "frames")]):
            frames.main()

    def fake_clip(video, clip, out, fps, width, dense, first_take, parts):
        return [{"clip": clip, "blur": 0, "folder": parts[0][2]}]

    with patch.object(frames, "extract_clip", side_effect=fake_clip):
        extract(plain, b, b_reverse)
    kept = json.loads((root / "frames.json").read_text(encoding="utf-8"))["frames"]
    assert [f["folder"] for f in kept] == ["stairs2-3", "stairsB2-3", "stairsB3-2"]

    with patch.object(frames, "extract_clip") as decode:
        for first, second in ((plain, a), (b, b_retake), (b, b)):
            try:
                extract(first, second)
            except SystemExit as exc:
                assert "same direction" in str(exc), exc
            else:
                raise AssertionError(f"duplicate stairs takes accepted: {first.name}, {second.name}")
        decode.assert_not_called()

print("takecheck: names, stairs direction, ingest labels and duplicate takes OK")

# The first video may be the tracking stream. An attached cover is never the camera.
tracks = {"format": {"duration": "10.5"}, "streams": [
    {"index": 0, "codec_type": "video", "width": 640, "height": 480, "duration": "10"},
    {"index": 1, "codec_type": "video", "width": 1920, "height": 1080, "duration": "8",
     "avg_frame_rate": "30000/1001", "start_time": "0.4", "side_data_list": [{"rotation": -90}]},
    {"index": 2, "codec_type": "video", "width": 4000, "height": 4000, "disposition": {"attached_pic": 1}}]}
with patch.object(video_probe, "ffprobe", return_value="ffprobe"), patch.object(video_probe.subprocess, "run") as run:
    run.return_value.stdout = json.dumps(tracks)
    v = frames.probe("phone.mp4")
    assert (v["index"], v["width"], v["height"], v["duration"], v["start_offset"]) == (1, 1080, 1920, 8, .4)
    assert takecheck.probe("phone.mp4")["duration_s"] == 8

with TemporaryDirectory() as tmp, patch.object(takecheck, "probe", return_value={"duration_s": 8}):
    video = Path(tmp) / "R01_FF_Corridor.mp4"
    video.touch()
    assert takecheck.check(video, stock=True)["stock"]
    with patch.object(takecheck, "probe", return_value={"duration_s": 2}):
        assert "accidental stop" in takecheck.check(video, stock=True)["problems"][0]
    assert takecheck.check(video)["problems"]
    meta = video.with_name(video.stem + "_meta.json")
    marks = video.with_name(video.stem + "_marks.csv")
    poses = video.with_name(video.stem + "_poses.csv")
    t0 = 750000000000000001
    header = "timestamp_ns,tracking_state,failure_reason,tx,ty,tz,qx,qy,qz,qw\n"
    rows = [f"{t0 + i * 100000000},TRACKING,NONE,{i / 10},0,0,0,0,0,1\n" for i in range(81)]
    poses.write_text(header + "".join(rows))
    data = dict(take=video.stem, stop_reason="user_stop", status="saved", pose_rows=81, mark_count=1)
    meta.write_text(json.dumps(data))
    assert "marks" in takecheck.check(video)["problems"][0]
    marks.write_text(f"timestamp_ns,mark_number\n{t0 + 1},1\n")
    assert "timestamp" in takecheck.check(video)["problems"][0]  # even a 1 ns mismatch survives
    marks.write_text(f"timestamp_ns,mark_number\n{t0},1\n")
    result = takecheck.check(video, tape=8)
    assert result["marks"] == 1 and not result["problems"], result
    poses.write_text(header + "".join(rows).replace(",NONE,3.0,", ",NONE,3.8,"))
    with patch.object(takecheck, "turn_sync", return_value={"video_lag_s": .067}):
        result = takecheck.check(video, sync=True)
    assert result["tracking_jumps"] == 2 and result["problems"]
    assert result["largest_jump"] == {"from_s": 2.9, "step_m": .9, "dt_ms": 100.0}
    assert result["sync"]["video_lag_s"] == .067 and result["marks"] == 1
    anchored = header.strip() + ",raw_tx,raw_ty,raw_tz\n"
    anchored += "".join(f"{row.strip()},{i / 10 + (.86 if i >= 30 else 0)},0,0\n" for i, row in enumerate(rows))
    poses.write_text(anchored)
    result = takecheck.check(video, tape=8)
    assert result["raw_tracking_jumps"] == 1 and not result["tracking_jumps"] and not result["problems"]
    poses.write_text(header + "".join(rows))
    meta.write_text(json.dumps(data | {"status": "incomplete"}))
    assert "incomplete" in takecheck.check(video)["problems"][0]
    meta.unlink()
    poses.write_text(header + "".join(rows[:30] + rows[48:]))
    assert "no tracked pose" in takecheck.check(video)["problems"][0]
    for bad in (rows[0], "truncated\n", rows[1].replace("0.1", "nan")):
        poses.write_text(header + rows[0] + bad)
        assert "invalid capture log" in takecheck.check(video)["problems"][0]
    assert name_problem("R01_B0_Room")
    assert not duplicate_stairs(["R01_Stairs_0F-FF"])

print("takecheck: camera stream, incomplete takes, pose gaps and mark pairing OK")

# A quarter turn and return with the image changes six frames later than the logged heading.
t = np.arange(240) / 30
angle = (np.clip(t - 2, 0, 1) - np.clip(t - 5, 0, 1)) * np.pi / 2
look = np.column_stack((np.sin(angle), np.zeros_like(t), np.cos(angle)))
levels = (np.roll(angle, 6) * 125).astype(np.uint8)
with patch.object(takecheck, "read_poses", return_value=(t, None, look)), patch.object(takecheck, "ffmpeg"), \
        patch.object(takecheck.subprocess, "run") as run:
    run.return_value.stdout = np.repeat(levels, 90 * 160).tobytes()
    assert takecheck.turn_sync(Path("R96_FF_Sync.mp4"), {"index": 1})["video_lag_s"] == .2
print("takecheck: turn lag sign and magnitude OK")

# Keep the original clock for marks while separating the two stair walks for the tour.
with TemporaryDirectory() as tmp:
    root = Path(tmp)
    video = root / "R00_FF_Walk.mp4"
    subprocess.run([ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=6:duration=32",
                    "-c:v", "mpeg4", str(video)], check=True)
    sections = root / "R00_FF_Walk_sections.csv"
    sections.write_text("start_s,take\n0,R01_FF_Corridor\n8,R02_Stairs_FF-SF\n16,R03_SF_Corridor\n24,R04_Stairs_SF-FF\n")
    assert not takecheck.check(video, stock=True)["problems"]
    with patch.object(sys, "argv", ["frames.py", str(video), "--fps", "1", "--out", str(root / "frames")]):
        frames.main()
    kept = json.loads((root / "frames.json").read_text())["frames"]
    assert len(kept) == 32 and {f["clip"] for f in kept} == {1}
    for f in kept:
        i = int(f["time"] // 8)
        assert f["folder"] == ["floor2", "stairs2-3", "floor3", "stairs3-2"][i]
        assert f["name"].startswith(f"c{i+1:02d}_") and f["take"].startswith(f"R{i+1:02d}_")
    for row in ("8,R02_SF_Corridor", "0,R02_Stairs_FF-SF", "33,R02_Stairs_FF-SF", "nan,R02_FF_Room"):
        sections.write_text(f"start_s,take\n0,R01_FF_Corridor\n{row}\n")
        assert takecheck.check(video, stock=True)["problems"], row
    sections.unlink()
    original = video.rename(root / "VID 1042.mp4")
    field = root / "field"
    answers = ["multi", "1", "0:03", "0:15", "back", "0:08", "2", "1 2 A", "back", "1 2 B", "16", "2", "0:24", "2 1 B", "",
               "145", "n", "", "Lobby", "", "Lab", "10 9", "15"]
    with patch("builtins.input", side_effect=answers):
        stock_walk(root, field, guide=True)
    working, = (field / "videos").glob("*.mp4")
    assert working.read_bytes() == original.read_bytes()
    assert [v[2] for v in takecheck.folders.sections(working)] == ["floor2", "stairsB2-3", "floor3", "stairsB3-2"]
    assert not takecheck.check(working, stock=True, decode=True)["problems"]
    with patch("builtins.input", side_effect=[""] * 9):
        stock_walk(root, field, guide=True)
    with (field / "capture_log.csv").open(encoding="utf-8") as f:
        log = list(csv.DictReader(f))
    assert len(log) == 4 and {row["original_file"] for row in log} == {original.name}
    assert json.loads((field / "measurements.json").read_text())["stairs"][0]["flights"] == [10, 9]
print("takecheck: continuous walk, original timestamps and separate stair directions OK")
