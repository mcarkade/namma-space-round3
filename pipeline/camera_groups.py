"""Assign one shared lens calibration to each group of capture videos."""


def parse(spec, count):
    """One positive number per source video, in frames.json order."""
    if spec is None:
        return None
    fields = [s.strip() for s in spec.split(",")]
    if len(fields) != count or any(not s.isdecimal() or int(s) < 1 for s in fields):
        raise ValueError(f"--camera-groups needs one positive number per input video ({count} total), "
                         "separated by commas. Repeat a number for the same lens, e.g. 1,1,2.")
    return [int(s) for s in fields]


def partition(labels, frames, names):
    """Group the images by source video. One video can have several numbered takes."""
    if labels is None:
        return {1: names}
    by_name = {}
    for frame in frames:
        name, clip = frame.get("name"), frame.get("clip")
        if not name or name in by_name or type(clip) is not int or not 1 <= clip <= len(labels):
            raise ValueError(f"--camera-groups: check the frame name and clip number for {name!r} in frames.json.")
        by_name[name] = labels[clip - 1]
    groups = {}
    for name in names:
        if name not in by_name:
            raise ValueError(f"--camera-groups: {name} is missing from frames.json.")
        groups.setdefault(by_name[name], []).append(name)
    return groups
