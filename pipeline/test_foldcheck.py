"""python pipeline/test_foldcheck.py"""
import numpy as np

from foldcheck import isolated, problems


def walk(gap=0.0):
    """Out and back in a 20 m corridor at 0.5 m/s, 6 frames per second, 3 s turn at the far end.
    gap: seconds without poses around the middle of the turn."""
    t = np.arange(0, 83, 1 / 6)
    x = np.where(t < 40, 0.5 * t, np.where(t < 43, 20.0, 20 - 0.5 * (t - 43)))
    ang = np.where(t < 40, 0, np.where(t < 43, (t - 40) / 3 * np.pi, np.pi))
    pos = np.stack([x, np.full_like(t, 1.4), np.zeros_like(t)], 1)
    look = np.stack([np.cos(ang), np.zeros_like(t), np.sin(ang)], 1)
    keep = np.abs(t - 41.5) >= gap / 2
    return t[keep], pos[keep], look[keep]


def fold(t, pos, look):
    """The walk back laid over the corridor turned by 180 degrees: x -> 20 - x, heading reversed."""
    back = t > 41.5
    pos, look = pos.copy(), look.copy()
    pos[back, 0] = 20 - pos[back, 0]
    look[back] = -look[back]
    return t, pos, look


def test_true_walk_passes():
    for gap in (0, 2.5, 5, 10):
        assert problems(*walk(gap)) == [], gap


def test_folded_walk_is_found_without_a_gap_in_a_short_gap_and_in_a_long_one():
    for gap, kind in ((0, "jump"), (0.9, "jump"), (2.5, "jump"), (6, "jump"), (16, "backwards"), (25, "backwards")):
        t, pos, look = fold(*walk(gap))
        got = problems(t, pos, look)
        assert len(got) == 1 and got[0]["kind"] == kind, (gap, got)


def test_short_jump_and_jump_just_over_a_second():
    t, pos, look = walk()
    pos[t > 20, 2] += 1.2
    assert [p["kind"] for p in problems(t, pos, look)] == ["jump"]
    t, pos, look = walk()
    k = (t < 20) | (t > 21.04)
    t, pos, look = t[k], pos[k].copy(), look[k]
    pos[t > 20.5, 2] += 11.9
    assert [p["kind"] for p in problems(t, pos, look)] == ["jump"]


def test_one_misplaced_frame_is_isolated_and_a_fold_is_not():
    t, pos, look = walk()
    pos = pos.copy(); pos[100, 2] += 4.0
    assert isolated(t, pos) == [100]
    keep = np.arange(len(t)) != 100
    assert problems(t[keep], pos[keep], look[keep]) == []
    assert isolated(*walk()[:2]) == []
    for gap in (0, 2.5, 6, 16):
        assert isolated(*fold(*walk(gap))[:2]) == [], gap
    pos2 = walk()[1].copy(); pos2[100:102, 2] += 4.0   # two frames in a row are not one misplaced frame
    assert isolated(t, pos2) == []


def test_walking_on_through_a_long_gap_passes():
    t, pos, look = walk()
    k = (t < 10) | (t > 25)
    assert problems(t[k], pos[k], look[k]) == []


def test_tour_does_not_fill_a_jump_or_smooth_across_it():
    from types import SimpleNamespace
    from export import take_path

    def image(x, heading):
        pose = SimpleNamespace(rotation=SimpleNamespace(matrix=lambda: np.diag([1., 1., heading])))
        return SimpleNamespace(projection_center=lambda: [x, 1.45, 0.], cam_from_world=lambda: pose)

    before = [image(x, 1) for x in np.arange(0., 2., .1)]
    after = [image(x, -1) for x in np.arange(47., 45., -.1)]
    path = take_path(before + after, .1, .5)
    assert path == take_path(before, .1, .5) + take_path(after, .1, .5)
    assert len(path) > 20 and all(x < 2 or x > 45 for x, *_ in path)
    assert take_path([image(-10., 1)] + before, .1, .5) == take_path(before, .1, .5)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
