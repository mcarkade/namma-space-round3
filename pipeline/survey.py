"""Check the survey before a ZIP leaves the capture site, using only Python's standard library."""
import math
from statistics import mean

from common import log
from folders import floor_number, floor_pair


def positive(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def taped_spacing(meas):
    """Compute the rise in metres. Average separate staircases connecting the same two floors."""
    heights = {}
    for stair in meas.get("stairs", []):
        if not isinstance(stair, dict) or not isinstance(stair.get("between"), str):
            raise ValueError("Each staircase needs two floor codes in between, such as GF-FF.")
        a, b = floor_pair(stair["between"])
        name = f"Stairs {stair['between']} {stair.get('staircase', 'A')}"
        risers, steps = stair.get("riser_cm"), stair.get("steps")
        if isinstance(risers, list):
            risers = [r for r in risers if r is not None]
        if not isinstance(risers, list) or not risers or not all(positive(r) for r in risers):
            raise ValueError(f"{name}: fill riser_cm with the measured heights in centimetres and remove unused entries.")
        if type(steps) is not int or steps < 1:
            raise ValueError(f"{name}: enter the total number of rises in steps.")
        heights.setdefault(tuple(sorted((a, b))), []).append(mean(risers) * steps / 100)
    for pair, values in heights.items():
        if max(values) > 1.05 * min(values):
            log(f"Stair measurements for floors {pair} differ by over 5%. Using their mean.")
    return {pair: mean(values) for pair, values in heights.items()}


def validate(meas, folders, *, packing=False):
    if not isinstance(meas, dict) or not isinstance(meas.get("floor_names"), dict):
        raise ValueError("Enter floor_names for the floors you filmed.")
    names = {floor_number(code): name for code, name in meas["floor_names"].items()
             if isinstance(name, str) and name.strip()}
    floors = sorted({int(f[5:]) for f in folders})
    if not floors:
        raise ValueError("Include at least one floor clip alongside any stair footage.")
    for number in floors:
        if number not in names:
            raise ValueError(f"floor_names has no name for floor{number}. Match the floor codes in the video names.")
    height = meas.get("camera_height_cm")
    if height is not None and not positive(height):
        raise ValueError("camera_height_cm must be a positive number in centimetres.")
    if not height and len(floors) == 1:
        raise ValueError("Enter camera_height_cm, the measured height from the floor to the lens.")
    if not isinstance(meas.get("stairs", []), list):
        raise ValueError("Use a list for stairs. Use [] for a single floor.")
    spacing = taped_spacing(meas)
    if not height and not spacing:
        raise ValueError("Add the taped riser heights and step counts for the stairs.")
    if not height:
        log("A disconnected single floor cannot be scaled without camera_height_cm.")
    if not packing:
        return
    if type(meas.get("people_present", False)) is not bool:
        raise ValueError("Set people_present to true or false without quotes.")
    for a, b in zip(floors, floors[1:]):
        if (a, b) not in spacing:
            raise ValueError(f"Add a measured stair connection between {names[a]} and {names[b]}, or pack the floors separately.")
    for stair in meas.get("stairs", []):
        flights = stair.get("flights")
        if flights is not None and (not isinstance(flights, list) or not all(type(n) is int and n > 0 for n in flights)
                                    or sum(flights) != stair["steps"]):
            raise ValueError(f"Stairs {stair['between']}: the flight counts must add up to steps. Omit flights if unknown.")
