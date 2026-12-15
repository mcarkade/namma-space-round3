#!/usr/bin/env bash
# Builds the hand-over ZIP for the organizers' machine: the committed pipeline, the image recipe, the built
# viewer and the two viewer packages the export needs, and namma.sh as the one entry point. Nothing from
# this machine (paths, caches, scenes, team notes) goes in. Needs git, Node 22.12+ and Python 3 (Linux or Git Bash).
#   bash setup/make_handover.sh [OUT.zip] [--image namma.sif|namma-image.tar.gz] [--working-tree]
# --working-tree includes local edits and nonignored additions for rehearsal. Release builds use HEAD.
# --image packs a built image so the organizers' machine needs no internet: an Apptainer .sif (used as is), or a
# Docker image saved with `docker save namma-space | gzip > namma-image.tar.gz` (namma.sh loads it). Repeatable.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$REPO/../handover/namma_space.zip"
if [[ $# -gt 0 && $1 != --* ]]; then OUT="$1"; shift; fi
OUT="$(realpath -m "$OUT")"
[[ $OUT = *.zip ]] || { echo "output must end in .zip" >&2; exit 2; }
IMAGES=()
PREVIEW=0
while [ $# -gt 0 ]; do
  case "$1" in
    --image|--sif)
      [[ -f ${2:-} ]] || { echo "$1 needs an existing image file" >&2; exit 2; }
      IMAGES+=("$(realpath "$2")"); shift 2 ;;
    --working-tree) PREVIEW=1; shift ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
D="$STAGE/namma_space"
mkdir -p "$D"

sources=(namma.sh README.md requirements.txt pipeline setup viewer docs/licences.md team/measurements_template.json)
revision=$(git -C "$REPO" rev-parse HEAD)
if [ "$PREVIEW" = 1 ] || git -C "$REPO" cat-file -e "$revision:team/capture_log.csv" 2>/dev/null; then
  sources+=(team/capture_log.csv)
fi
if [ "$PREVIEW" = 1 ]; then
  # Keep the user's Git index intact. Use Git's normal filters, including LF for shell scripts.
  revision=$(
    cd "$REPO"
    export GIT_INDEX_FILE="$STAGE/index"
    git read-tree HEAD && git -c core.safecrlf=false add -A -- "${sources[@]}" && git write-tree
  )
  echo "Rehearsal only. Including local files from the working tree." >&2
fi
git -C "$REPO" -c core.autocrlf=false archive "$revision" "${sources[@]}" | tar -x -C "$D"
rm -rf "$D/setup/sharanga"
rm -f "$D/pipeline/eval_places.py" "$D/setup/windows.md" "$D/setup/wsl2.md" "$D/viewer/tools/stage_release.mjs"
printf '%s\n' "$revision" > "$D/REVISION"
mkdir -p "$D/input/videos"
mv "$D/team/"* "$D/input/"
rmdir "$D/team"
# Generate the test grid on a clean checkout. No captured rooms or model files go in the ZIP.
if [[ ! -f "$D/viewer/public/scenes/test-house/nav.bin" ]]; then
  node "$D/viewer/tools/make_test_scene.mjs"
fi
mv "$D/viewer/public/scenes/test-house" "$STAGE/fixture"
rm -rf "$D/viewer/public/scenes"
mkdir -p "$D/viewer/public/scenes/test-house"
cp "$STAGE/fixture/"{manifest.json,nav.bin,pois.json} "$D/viewer/public/scenes/test-house/"
echo "[]" > "$D/viewer/public/scenes/index.json"

(cd "$D/viewer" && PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci --no-audit --no-fund && npm run build)
# The export reads the encoder from these two packages; the rest of node_modules is build tooling.
mkdir "$STAGE/keep"
mv "$D/viewer/node_modules/@sparkjsdev" "$D/viewer/node_modules/three" "$STAGE/keep/"
rm -rf "$D/viewer/node_modules"; mkdir -p "$D/viewer/node_modules"
mv "$STAGE/keep/"* "$D/viewer/node_modules/"
cat > "$D/input/README.txt" <<'EOF'
For a prepared ZIP, run bash namma.sh. For an empty ZIP, supply input/videos and input/measurements.json first.
For a time limit, pass --budget-minutes with the processing minutes remaining. It limits extra mapping attempts.
Video names give the floor: R01_FF_Corridor.mp4, R02_Stairs_FF-SF.mp4 (README.md, "Input").
Keep R01_FF_Corridor_poses.csv, R01_FF_Corridor_meta.json and R01_FF_Corridor_marks.csv beside the corresponding video if recorded.
For logged stands, put capture_log.csv beside measurements.json and include the measured hold_offset_cm in the survey.
Enter official place_names by floor in measurements.json. A prepared input/plan/plan.json is used automatically.
Leave people_present false for empty areas. Set it to true if people appear, or pass --people when launching.
EOF
chmod +x "$D/namma.sh" "$D/setup/"*.sh
mkdir -p "$(dirname "$OUT")"
# Python's zipfile rather than zip: it is on every machine, and it marks the scripts executable even on Windows.
PYTHON=$(for p in python3 python; do "$p" -c "" 2>/dev/null && { echo "$p"; break; }; done)   # not the Windows Store stub
TEMP_ZIP=$(mktemp "$OUT.XXXXXXXX")
trap 'rm -rf "$STAGE"; rm -f "$TEMP_ZIP"' EXIT
"$PYTHON" - "$D" "$TEMP_ZIP" "${IMAGES[@]}" <<'EOF'
import hashlib, sys, zipfile
from pathlib import Path

root, out, *images = map(Path, sys.argv[1:])
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("namma_space/input/videos/", b"")
    for p in sorted(root.rglob("*")):
        if p.is_file():
            info = zipfile.ZipInfo.from_file(p, p.relative_to(root.parent).as_posix())
            info.create_system = 3
            info.external_attr = (0o100755 if p.suffix == ".sh" else 0o100644) << 16
            z.writestr(info, p.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    for image in images:
        if image.name.endswith(".tar.gz"):
            name = "namma-image.tar.gz"
        elif image.suffix == ".sif":
            name = "namma.sif"
        else:
            sys.exit(f"--image takes a .sif or a .tar.gz: {image}")
        path = "namma_space/" + name
        if path in z.namelist():
            sys.exit(f"Only supply one {name}")
        digest = hashlib.sha256()
        with image.open("rb") as src, z.open(zipfile.ZipInfo(path), "w", force_zip64=True) as dst:
            for data in iter(lambda: src.read(1 << 20), b""):
                digest.update(data)
                dst.write(data)
        z.writestr(path + ".sha256", f"{digest.hexdigest()}  {name}\n")
EOF
mv -f "$TEMP_ZIP" "$OUT"
echo "Wrote $OUT ($(du -h "$OUT" | cut -f1)) from $revision"
