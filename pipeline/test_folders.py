"""python pipeline/test_folders.py"""
from itertools import combinations

from folders import STAIR_WINDOW, floor_number, floor_pair, keeper, parse, video_folder

N_STAIRS = 20   # longer than STAIR_WINDOW, so the two ends of a flight are further apart than it


def walk():
    folder_of = {}
    for folder, n in (("floor1", 6), ("stairs1-2", N_STAIRS), ("floor2", 5), ("stairs2-1", N_STAIRS)):
        for i in range(n):
            folder_of[f"{folder}_{i:02d}"] = folder
    return sorted(folder_of), folder_of


def has(got, a, b):
    return tuple(sorted((a, b))) in got


def pairs(names, folder_of):
    """Every pair the matching rule allows."""
    keep = keeper(names, folder_of)
    return [(a, b) for a, b in combinations(sorted(names), 2) if keep(a, b)]


def test_floors_only_meet_through_stairs():
    names, folder_of = walk()
    got = set(pairs(names, folder_of))
    f = {p: {folder_of[p[0]], folder_of[p[1]]} for p in got}
    assert not any(v == {"floor1", "floor2"} for v in f.values())
    half = N_STAIRS // 2
    # walked up: first half meets floor1 only, second half floor2 only
    for i in range(N_STAIRS):
        s = f"stairs1-2_{i:02d}"
        assert (has(got, s, "floor1_00"), has(got, s, "floor2_00")) == ((True, False) if i < half else (False, True))
    # walked down: first half on floor2, second half on floor1
    assert has(got, "stairs2-1_00", "floor2_03")
    assert has(got, f"stairs2-1_{N_STAIRS - 1}", "floor1_03")
    assert not has(got, "stairs2-1_00", "floor1_03")
    # within a floor folder: every pair
    assert sum(1 for p in got if folder_of[p[0]] == folder_of[p[1]] == "floor1") == 15


def test_landings_of_different_floors_never_meet():
    names, folder_of = walk()
    got = set(pairs(names, folder_of))
    first, last = "stairs1-2_00", f"stairs1-2_{N_STAIRS - 1}"
    assert not has(got, first, last)                      # bottom and top of one flight
    assert has(got, f"stairs1-2_{N_STAIRS // 2 - 1:02d}", f"stairs1-2_{N_STAIRS // 2:02d}")   # joined at the half-landing
    assert has(got, "stairs1-2_09", f"stairs1-2_{9 + STAIR_WINDOW}")
    assert not has(got, "stairs1-2_09", f"stairs1-2_{10 + STAIR_WINDOW}")
    # the two stair walks: bottoms together, tops together, never a top with a bottom
    up_bottom, up_top = "stairs1-2_00", f"stairs1-2_{N_STAIRS - 1}"
    down_top, down_bottom = "stairs2-1_00", f"stairs2-1_{N_STAIRS - 1}"
    assert has(got, up_bottom, down_bottom) and has(got, up_top, down_top)
    assert not has(got, up_top, down_bottom) and not has(got, up_bottom, down_top)


def test_stairs_between_other_floors_do_not_meet():
    folder_of = {"stairs1-2_0": "stairs1-2", "stairs2-3_0": "stairs2-3", "floor2_0": "floor2"}
    got = set(pairs(sorted(folder_of), folder_of))
    assert ("stairs1-2_0", "stairs2-3_0") not in got


def test_video_names():
    assert video_folder("R01_GF_Corridor") == "floor1"
    assert video_folder("R07_FF_Room214") == "floor2"
    assert video_folder("R05_Stairs_GF-FF") == "stairs1-2"
    assert video_folder("R09_Stairs_FF-GF") == "stairs2-1"
    assert video_folder("IMG_4412") is None


def test_staircases_between_the_same_floors_split_independently():
    assert video_folder("R03_Stairs_FF-SF") == "stairs2-3"
    assert video_folder("R03_StairsA_FF-SF") == "stairs2-3"
    clips = {
        "R03_Stairs_FF-SF": "stairs2-3",
        "R04_Stairs_SF-FF": "stairs3-2",
        "R05_StairsB_FF-SF": "stairsB2-3",
        "R06_Stairsb_SF-FF_retake": "stairsB3-2",
    }
    folder_of = {"ff": "floor2", "sf": "floor3"}
    for stem, expected in clips.items():
        folder = video_folder(stem)
        assert folder == expected
        for i in range(N_STAIRS):
            folder_of[f"{stem}_{i:02d}"] = folder
    keep = keeper(list(folder_of), folder_of)

    for stem, (start, end) in zip(clips, (("ff", "sf"), ("sf", "ff")) * 2):
        for i in range(N_STAIRS):
            name = f"{stem}_{i:02d}"
            assert keep(name, start) == (i < N_STAIRS // 2)
            assert keep(name, end) == (i >= N_STAIRS // 2)
    half = N_STAIRS // 2
    assert keep(f"R05_StairsB_FF-SF_{half - 1:02d}", f"R05_StairsB_FF-SF_{half:02d}")
    assert not keep(f"R03_Stairs_FF-SF_{half - 1:02d}", f"R05_StairsB_FF-SF_{half:02d}")


def test_any_floor_code():
    assert [floor_number(c) for c in ("GF", "ff", "SF", "TF", "4F", "12F", "1F", "B1", "b2")] == \
        [1, 2, 3, 4, 5, 13, 2, 0, -1]
    assert video_folder("R11_4F_Lounge") == "floor5"
    assert video_folder("R12_Stairs_TF-4F") == "stairs4-5"
    assert video_folder("R02_B1_Parking") == "floor0"
    assert video_folder("R03_Stairs_B2-B1_west") == "stairs-1-0"
    assert parse("floor-1") == ("floor", -1)
    assert parse("stairs-1-0") == ("stairs", -1, 0)
    assert parse("stairs0--1") == ("stairs", 0, -1)
    assert video_folder("R04_StairsC_B1-B2") == "stairsC0--1"
    assert parse("stairsC0--1") == ("stairs", 0, -1)
    assert floor_pair("B1-GF") == (0, 1)
    for bad in ("0F", "B0", "XF", "G"):
        try:
            floor_number(bad)
        except SystemExit:
            continue
        raise AssertionError(bad)


def test_basement_walk_matches_through_stairs_only():
    folder_of = {"b": "floor0", "s0": "stairs0-1", "s1": "stairs0-1", "g": "floor1", "u": "floor2"}
    got = set(pairs(["b", "s0", "s1", "g", "u"], folder_of))
    assert ("b", "s0") in got and ("g", "s1") in got
    assert ("b", "g") not in got and ("g", "u") not in got


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
