#!/usr/bin/env bash
# Namma Space: phone videos and a taped survey in, a walkable web scene out. One command, any Linux GPU machine.
#
#   bash namma.sh                                # input/videos + input/measurements.json, scene id "venue"
#   bash namma.sh VIDEOS_DIR MEASUREMENTS.json --id techfest --name "Techfest venue"
#   bash namma.sh VIDEOS_DIR MEASUREMENTS.json --plan plan.json
#   bash namma.sh VIDEOS_DIR MEASUREMENTS.json --check   # 10-20 min: which parts to film again
#
# Resume by repeating the command. Output: output/site (open with bash namma.sh --serve),
# output/work/<id>/report.json and output/namma.log. Quick checks use output/checks/<id>.
#
# The pipeline runs in a container so that nothing on the machine matters except the NVIDIA driver:
#   1. Apptainer or Singularity with namma.sif beside this script (or NAMMA_SIF=path): used as is.
#   2. Docker with the NVIDIA toolkit and local namma-space image or namma-image.tar.gz.
#   3. Build a missing image with Apptainer or Docker (about an hour, needs internet).
# NAMMA_RUNTIME=apptainer|docker forces one. Exit codes follow run.py.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="$ROOT/output"
mkdir -p "$OUT" || exit 1
LOG="$OUT/namma.log"
say() { echo "[namma $(date +%H:%M:%S)] $*" | tee -a "$LOG"; }
die() { say "STOP: $1"; exit "${2:-1}"; }

if [ "${1:-}" = "--serve" ]; then
  [ -f "$OUT/site/index.html" ] || die "no output/site yet; run the pipeline first"
  port="${2:-8080}"
  say "Viewer at http://localhost:$port/ (Ctrl+C to stop)"
  exec python3 -m http.server "$port" --bind 127.0.0.1 --directory "$OUT/site"
fi

VIDEOS="$ROOT/input/videos"; MEAS="$ROOT/input/measurements.json"
if [ $# -gt 0 ] && [[ $1 != --* ]]; then
  [[ $# -ge 2 && $2 != --* ]] || die "supply both the videos folder and measurements.json" 2
  VIDEOS="$1"; MEAS="$2"; shift 2
fi
ID=venue; NAME=""; CHECK=0; PLAN=""; NAMES=""; PASS=()
if [ "$MEAS" = "$ROOT/input/measurements.json" ] && [ -f "$ROOT/input/plan/plan.json" ]; then
  PLAN="$ROOT/input/plan/plan.json"
fi
while [ $# -gt 0 ]; do
  case "$1" in
    --id|--name|--plan|--names)
      [[ -n ${2:-} && $2 != --* ]] || die "$1 needs a value" 2
      set -- "$1=$2" "${@:3}" ;;
    --id=*) ID="${1#*=}"; shift ;;
    --name=*) NAME="${1#*=}"; shift ;;
    --plan=*) PLAN="${1#*=}"; shift ;;
    --names=*) NAMES="${1#*=}"; shift ;;
    --work|--work=*|--measurements|--measurements=*) die "namma.sh sets $1 from the input paths and scene id" 2 ;;
    --check) CHECK=1; PASS+=("$1"); shift ;;
    *) PASS+=("$1"); shift ;;
  esac
done
[[ $ID =~ ^[a-zA-Z0-9_.-]+$ && $ID != . && $ID != .. && ${ID,,} != index.json ]] || die "invalid scene id '$ID'" 2
[ -n "$NAME" ] || NAME="$ID"
# The capture cannot be filmed again once the build runs, so quality warnings allow publication when a model exists. Mapping
# is still retried, and report.json lists any check that failed. NAMMA_STRICT=1 stops at the checks instead.
if [ "$CHECK" -eq 0 ] && [ "${NAMMA_STRICT:-0}" != 1 ] && ! printf '%s\n' "${PASS[@]:-}" | grep -q -- '--publish-anyway'; then
  PASS+=(--publish-anyway)
fi
[ -d "$VIDEOS" ] || die "no videos folder at $VIDEOS" 2
[ -f "$MEAS" ] || die "no survey at $MEAS" 2
VIDEOS="$(cd "$VIDEOS" && pwd)"; MEAS="$(cd "$(dirname "$MEAS")" && pwd)/$(basename "$MEAS")"
n_videos=$(find "$VIDEOS" -maxdepth 2 -type f \( -iname '*.mp4' -o -iname '*.mov' -o -iname '*.m4v' -o -iname '*.mkv' -o -iname '*.avi' \) | wc -l)
[ "$n_videos" -gt 0 ] || die "no videos (.mp4/.mov) in $VIDEOS" 2
if [ "$CHECK" -eq 0 ] && [ ! -f "$ROOT/viewer/dist/index.html" ]; then
  die "missing built viewer. Use the hand-over ZIP or run (cd viewer && npm ci && npm run build) first"
fi

say "=== Namma Space: $n_videos videos from $VIDEOS, survey $MEAS, scene '$ID' ==="

# --- Machine check: what it has, and whether it is enough. ---
command -v nvidia-smi >/dev/null || die "no NVIDIA driver (nvidia-smi not found)"
gpu=$(nvidia-smi --query-gpu=name,memory.total,compute_cap,driver_version --format=csv,noheader,nounits | sed -n '1p') || die "nvidia-smi could not read the GPU"
say "GPU: $gpu ($(nvidia-smi -L | wc -l) in all; the pipeline uses one)"
IFS=, read -r g_name g_mem g_cap g_drv <<<"$gpu"
g_cap=${g_cap// /}; g_mem=${g_mem// /}; g_drv=${g_drv// /}
awk -v cap="$g_cap" 'BEGIN{exit !(cap+0 >= 7.5)}' || die "GPU compute capability $g_cap; the image needs 7.5 or newer (T4, A100, H100, RTX 20xx and later)"
[ "${g_drv%%.*}" -ge 570 ] || say "WARNING: driver $g_drv; CUDA 12.8 needs 570 or newer"
free_gb=$(df -k --output=avail "$OUT" | awk 'NR==2{print int($1/1048576)}')
say "CPU: $(nproc) cores, RAM: $(free -g | awk '/Mem:/{print $2}') GB, free disk under output/: $free_gb GB"
[ "$free_gb" -ge 40 ] || die "only $free_gb GB free under $OUT; about 40 GB is needed"
# Gaussian budget by GPU memory: 1.5M is tested on 24 GB (RTX 5090 32 GB), 400k on 6 GB.
if ! printf '%s\n' "${PASS[@]:-}" | grep -q -- '--cap-max'; then
  if [ "$g_mem" -lt 12000 ]; then PASS+=(--cap-max 400000)
  elif [ "$g_mem" -lt 20000 ]; then PASS+=(--cap-max 1000000); fi
fi

# --- Container. ---
SIF="$(realpath -m "${NAMMA_SIF:-$ROOT/namma.sif}")"
APPT=$(command -v apptainer || command -v singularity || true)
RUNTIME="${NAMMA_RUNTIME:-}"
if [ -z "$RUNTIME" ]; then
  if [ -n "$APPT" ] && [ -f "$SIF" ]; then RUNTIME=apptainer
  elif command -v docker >/dev/null && docker info >/dev/null 2>&1 &&
       { [ -z "$APPT" ] || [ -f "$ROOT/namma-image.tar.gz" ] || docker image inspect namma-space >/dev/null 2>&1; }; then RUNTIME=docker
  elif [ -n "$APPT" ]; then RUNTIME=apptainer
  else die "neither Apptainer/Singularity nor a working Docker found. Install one as described in README.md"; fi
fi
bind_dirs=("$ROOT" "$VIDEOS" "$(dirname "$MEAS")")
bind_input() {
  local path
  path=$(realpath -m "$2")
  if [ -f "$path" ]; then bind_dirs+=("$(dirname "$path")"); fi
  PASS+=("$1" "$path")
}
if [ -n "$PLAN" ]; then bind_input --plan "$PLAN"; fi
if [ -n "$NAMES" ]; then bind_input --names "$NAMES"; fi
mapfile -t binds < <(printf '%s\n' "${bind_dirs[@]}" | sort -u)
if [ "$RUNTIME" = apptainer ]; then
  [ -n "$APPT" ] || die "NAMMA_RUNTIME=apptainer but apptainer is not installed"
  if [ ! -f "$SIF" ]; then
    say "No image at $SIF: building it from setup/namma.def (about an hour, needs internet)"
    (cd "$ROOT" && "$APPT" build --fakeroot "$SIF" setup/namma.def) >>"$LOG" 2>&1 \
      || (cd "$ROOT" && "$APPT" build "$SIF" setup/namma.def) >>"$LOG" 2>&1 \
      || die "image build failed; see $LOG"
  fi
  X=("$APPT" exec --nv --cleanenv --env "NAMMA_WORK=$OUT/cache")
  if [ "${NAMMA_COLMAP_CPU:-}" = 1 ]; then X+=(--env NAMMA_COLMAP_CPU=1); fi
  for b in "${binds[@]}"; do X+=(--bind "$b"); done
  X+=("$SIF")
elif [ "$RUNTIME" = docker ]; then
  docker info >/dev/null 2>&1 || die "Docker is unavailable. Check that the daemon is running."
  if ! docker image inspect namma-space >/dev/null 2>&1; then
    if [ -f "$ROOT/namma-image.tar.gz" ]; then say "Loading the image"; docker load -i "$ROOT/namma-image.tar.gz" >>"$LOG" 2>&1 || die "docker load failed"
    else say "Building the Docker image (about an hour, needs internet)"; docker build -f "$ROOT/setup/Dockerfile" -t namma-space "$ROOT" >>"$LOG" 2>&1 || die "docker build failed; see $LOG"; fi
  fi
  X=(docker run --rm --gpus all --shm-size=16g -u "$(id -u):$(id -g)" -e HOME=/tmp -e "NAMMA_WORK=$OUT/cache" -w "$ROOT")
  if [ "${NAMMA_COLMAP_CPU:-}" = 1 ]; then X+=(-e NAMMA_COLMAP_CPU=1); fi
  for b in "${binds[@]}"; do X+=(-v "$b:$b"); done
  X+=(namma-space)
else
  die "NAMMA_RUNTIME must be docker or apptainer" 2
fi
"${X[@]}" python -c "import torch, gsplat, pycolmap; assert torch.cuda.is_available(), 'no GPU inside the container'; print('container ok:', torch.cuda.get_device_name(0))" 2>&1 | tee -a "$LOG" \
  | grep "container ok" || die "the container cannot use the GPU; see $LOG"

# --- Pipeline. ---
WORK="$OUT/work/$ID"
if [ "$CHECK" -eq 1 ]; then WORK="$OUT/checks/$ID"; fi
mkdir -p "$WORK" || die "cannot create $WORK"
say "Running the pipeline (log: $LOG; run again to resume)"
t0=$(date +%s)
"${X[@]}" python "$ROOT/pipeline/run.py" "$VIDEOS" --measurements "$MEAS" --id "$ID" --name "$NAME" --work "$WORK" "${PASS[@]}" 2>&1 | tee -a "$LOG"
code=${PIPESTATUS[0]}
say "Pipeline finished with code $code after $(( ($(date +%s) - t0) / 60 )) min"
[ "$code" -eq 0 ] || exit "$code"
[ "$CHECK" -eq 1 ] && exit 0

# --- The viewer, ready to serve: the built app plus this scene. ---
SITE=$(mktemp -d "$OUT/site.XXXXXXXX") || die "cannot create the site under $OUT"
trap 'rm -rf "$SITE"' EXIT
for item in "$ROOT/viewer/dist/"*; do
  [ "$(basename "$item")" = scenes ] && continue
  cp -r "$item" "$SITE/" || die "could not copy $item"
done
mkdir "$SITE/scenes" &&
  cp -r "$ROOT/viewer/public/scenes/$ID" "$SITE/scenes/$ID" &&
  cp "$WORK/stage/public/scenes/index.json" "$SITE/scenes/" &&
  [ -f "$SITE/scenes/$ID/manifest.json" ] || die "could not assemble the scene in output/site"
if [ -d "$OUT/site" ]; then
  rm -rf "$OUT/site.previous" && mv "$OUT/site" "$OUT/site.previous" || die "could not keep the previous site"
fi
if ! mv "$SITE" "$OUT/site"; then
  if [ -d "$OUT/site.previous" ]; then mv "$OUT/site.previous" "$OUT/site"; fi
  die "could not publish output/site"
fi
say "Saved output/site. Review output/work/$ID/report.json before use."
say "Inspect the scene: bash namma.sh --serve, then open /?scene=$ID."
