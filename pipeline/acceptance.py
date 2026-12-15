"""Check the copy people will open, after exporting the final POIs from the editor."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def fingerprint(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for data in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(data)
        return digest.hexdigest()


def destinations(scene, floors, problems):
    if not (scene / "pois.json").is_file():
        problems.append("Export the reviewed pins as pois.json into the site scene.")
        pois = []
    else:
        pois = load(scene / "pois.json")
    drafts = [p["name"] for p in pois if p["position"] is None]
    if drafts:
        problems.append("Unplaced pins: " + ", ".join(drafts))
    roster = scene / "place_names.json"
    if not roster.exists():
        problems.append("No official place list. Check each floor against the organizers' list.")
        return {"required": None, "unplaced": drafts}

    def identity(p):
        floor = p["floor"]
        name = " ".join(p["name"].lower().split())
        if type(floor) is not int or not 0 <= floor < len(floors) or not name:
            raise ValueError(f"Invalid floor or name in {p!r}")
        return floor, name

    required = Counter(identity(p) for p in load(roster))
    placed = Counter(identity(p) for p in pois if p["position"] is not None)
    missing = [f"{floors[i]['name']}: {name}" for i, name in (required - placed).elements()]
    if not required:
        problems.append("The official place list is empty.")
    if missing:
        problems.append("Missing official places: " + ", ".join(missing))
    for i, floor in enumerate(floors):
        if not any(j == i for j, _ in required):
            problems.append(f"No official places listed on {floor['name']}. Confirm the scope.")
    return {"required": required.total(), "matched": (required & placed).total(),
            "missing": missing, "unplaced": drafts}


def check(scene, run):
    problems = []
    result = {"scene": scene.name, "problems": problems}
    manifest = load(scene / "manifest.json")
    floors = manifest["floors"]
    models = manifest.get("storeySplats") or [manifest["splat"]]
    if manifest.get("storeySplats") and len(models) != len(floors):
        problems.append("Number of per-floor models differs from the floor count.")
    files = ["manifest.json", manifest["nav"]["file"], *models]
    index = scene.parent / "index.json"
    if not index.is_file() or not any(row.get("id") == scene.name and row.get("name") == manifest["name"]
                                      for row in load(index)):
        problems.append("Missing or mismatched scenes/index.json entry.")
    if not (scene.parent.parent / "index.html").is_file():
        problems.append("The site is missing index.html.")
    hashes = {}
    for name in [*files, "pois.json", "place_names.json", "tour.json"]:
        path = scene / name
        if path.is_file() and path.stat().st_size:
            hashes[name] = fingerprint(path)
        elif name in files:
            problems.append(f"Missing or empty scene file: {name}")
    result["sha256"] = hashes
    if run and (run / "report.json").is_file():
        build = load(run / "report.json")
        if build.get("published") is not True:
            problems.append("The build did not publish this scene. Check the selected run and site.")
        problems.extend(build["problems"])
        staged = run / "stage" / "public" / "scenes" / scene.name
        if (staged / "tour.json").exists() or "tour.json" in hashes:
            files.append("tour.json")
        for name in files:
            source = staged / name
            if not source.is_file() or fingerprint(source) != hashes.get(name):
                problems.append(f"Site and build disagree on {name}. Check for an older export.")
        result["build"] = {k: build.get(k) for k in ("frames_placed", "minutes", "scale_error")}
    else:
        problems.append("No matching build report found. Only the exported scene was checked.")

    result["places"] = destinations(scene, floors, problems)
    for label, script in (("routes", ROOT / "viewer/tools/check_routes.mjs"),
                          ("walk", ROOT / "pipeline/walkcheck.mjs")):
        if label == "routes" and "pois.json" not in hashes:
            continue
        proc = subprocess.run(["node", str(script), str(scene)], capture_output=True, encoding="utf-8")
        if proc.stdout.strip():
            result[label] = json.loads(proc.stdout)
        if proc.returncode or label not in result:
            problems.append(f"{label} check failed: {proc.stderr.strip() or 'see failures in the report'}")
    routes = result.get("routes", {})
    for door in routes.get("doorsToCheck", []):
        problems.append(f"Confirm the name and doorway for {door['name']} on {door['floor']} in the editor, then export again.")
    if routes and (routes["reached"] != routes["pairs"] or routes["blockedRoutes"]):
        problems.append("Some routes failed. Inspect routes.failures.")
    if len(floors) > 1 and routes and not routes["crossFloorPairs"]:
        problems.append("No route between floors was tested.")
    walk = result.get("walk", {})
    if walk:
        for floor in walk["floors"]:
            if not floor["walker_reach_m2"]:
                problems.append(f"No reachable surface on {floor['name']}.")
        path = walk.get("filmed_path")
        if not path or not path["points"]:
            problems.append("The filmed path could not be checked.")
        elif path["reached"] < path["points"]:
            problems.append(f"Inspect {path['points'] - path['reached']} missed camera positions.")
        stairs = walk.get("stairs_takes") or []
        if len(floors) > 1 and not stairs:
            problems.append("No individual stair takes were checked.")
        for stair in stairs:
            if not stair["connected"]:
                problems.append(f"Inspect stair take {stair['take']} from {stair['from']} to {stair['to']}.")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene", type=Path, help="the actual site/scenes/<id> folder")
    parser.add_argument("--run", type=Path, help="matching output/work/<id> folder")
    args = parser.parse_args()
    try:
        report = check(args.scene, args.run)
    except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        report = {"scene": args.scene.name, "problems": [f"Could not check the export: {exc}"]}
    json.dump(report, sys.stdout, indent=2)
    print()
    return int(bool(report["problems"]))


if __name__ == "__main__":
    raise SystemExit(main())
