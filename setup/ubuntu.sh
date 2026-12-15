#!/usr/bin/env bash
# One-time setup on Ubuntu 22.04 or 24.04 with an NVIDIA GPU (tested target: RTX 5090, CUDA 12.8).
# Builds COLMAP 4.2.1 and gsplat 1.5.3 for this GPU and creates the Python environment.
# Everything goes into ../work next to the repository; nothing is installed system-wide except apt packages.
#   bash setup/ubuntu.sh
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
WORK="${NAMMA_WORK:-$REPO/../work}"
mkdir -p "$WORK/src"
WORK="$(cd "$WORK" && pwd)"
echo "Repository: $REPO"
echo "Work folder: $WORK"

command -v nvidia-smi >/dev/null || { echo "No NVIDIA driver found. Install the driver first."; exit 1; }
if ! command -v nvcc >/dev/null; then
  for d in /usr/local/cuda-12.8 /usr/local/cuda; do [ -x "$d/bin/nvcc" ] && export PATH="$d/bin:$PATH" && break; done
fi
if ! command -v nvcc >/dev/null; then
  echo "== CUDA toolkit 12.8 =="
  . /etc/os-release
  curl -fsSL -o /tmp/cuda-keyring.deb "https://developer.download.nvidia.com/compute/cuda/repos/ubuntu${VERSION_ID//./}/x86_64/cuda-keyring_1.1-1_all.deb"
  sudo dpkg -i /tmp/cuda-keyring.deb
  sudo apt-get update
  sudo apt-get install -y cuda-toolkit-12-8
  export PATH="/usr/local/cuda-12.8/bin:$PATH"
fi
command -v nvcc >/dev/null || { echo "CUDA toolkit 12.8 (nvcc) is needed: https://developer.nvidia.com/cuda-12-8-0-download-archive"; exit 1; }
export CUDA_HOME="$(dirname "$(dirname "$(command -v nvcc)")")"
GPU_ARCH="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader | head -1)"   # 12.0 on an RTX 5090
echo "GPU compute capability $GPU_ARCH, CUDA at $CUDA_HOME"

echo "== System packages =="
sudo apt-get update
sudo apt-get install -y git cmake ninja-build build-essential ffmpeg curl python3-dev \
  libboost-program-options-dev libboost-graph-dev libboost-system-dev libeigen3-dev \
  libopenimageio-dev openimageio-tools libopenexr-dev libopencv-dev libmetis-dev libgoogle-glog-dev libgtest-dev libgmock-dev \
  libsqlite3-dev libglew-dev libcgal-dev libceres-dev libcurl4-openssl-dev libssl-dev
if ! command -v npm >/dev/null || ! node -e 'const [m,n] = process.versions.node.split(".").map(Number); process.exit(m > 22 || (m === 22 && n >= 12) || (m === 20 && n >= 19) ? 0 : 1)'; then
  curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
  sudo apt-get install -y nodejs
fi

echo "== COLMAP 4.2.1 (CUDA) =="
if [ ! -x "$WORK/colmap/bin/colmap" ]; then
  [ -d "$WORK/src/colmap" ] || git clone --depth 1 --branch 4.2.1 https://github.com/colmap/colmap.git "$WORK/src/colmap"
  # ONNX off: the pipeline uses SIFT only, and the onnxruntime 1.30.0 download COLMAP 4.2.1 fetches is gone (404).
  cmake -S "$WORK/src/colmap" -B "$WORK/src/colmap/build" -GNinja -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_CUDA_ARCHITECTURES="${GPU_ARCH/./}" -DGUI_ENABLED=OFF -DONNX_ENABLED=OFF -DCMAKE_INSTALL_PREFIX="$WORK/colmap"
  cmake --build "$WORK/src/colmap/build"
  cmake --install "$WORK/src/colmap/build"
fi
"$WORK/colmap/bin/colmap" -h | sed -n '1,2p'

echo "== Python environment =="
command -v uv >/dev/null || { curl -LsSf https://astral.sh/uv/install.sh | sh; export PATH="$HOME/.local/bin:$PATH"; }
export UV_SYSTEM_CERTS=1   # trust the OS certificate store, needed behind a TLS-inspecting proxy such as Cloudflare WARP
export UV_HTTP_TIMEOUT=300 UV_HTTP_RETRIES=10   # the CUDA wheels are large and the connection can be slow
[ -d "$WORK/env" ] || uv venv --python 3.12 "$WORK/env"
PY="$WORK/env/bin/python"
uv pip install --python "$PY" torch==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cu128
uv pip install --python "$PY" -r "$REPO/requirements.txt" setuptools wheel

echo "== gsplat 1.5.3 built for this GPU =="
if ! "$PY" -c "from gsplat import csrc" 2>/dev/null; then   # the compiled CUDA extension
  [ -d "$WORK/src/gsplat" ] || git clone --recursive --depth 1 --branch v1.5.3 https://github.com/nerfstudio-project/gsplat.git "$WORK/src/gsplat"
  TORCH_CUDA_ARCH_LIST="$GPU_ARCH" MAX_JOBS="$(nproc)" uv pip install --python "$PY" --no-build-isolation "$WORK/src/gsplat"
fi
"$PY" -c "import torch, gsplat; print('torch', torch.__version__, 'CUDA', torch.cuda.is_available(), torch.cuda.get_device_name(0)); print('gsplat', gsplat.__version__)"

echo "== Image-retrieval index for loop closure =="
(cd "$REPO/pipeline" && "$PY" -c "from common import vocab_tree; import sys; sys.exit(vocab_tree() is None)")

echo "== Viewer =="
(cd "$REPO/viewer" && npm ci && npm run build)

echo
echo "Setup complete. Run the pipeline with:"
printf '  %q %q raw_capture/R*.MOV --measurements measurements.json --id office --name "Office"\n' "$PY" "$REPO/pipeline/run.py"
