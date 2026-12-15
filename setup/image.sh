#!/usr/bin/env bash
# Installs the whole pipeline into an Ubuntu 24.04 + CUDA 12.8 image. Run as root inside the image build,
# by setup/namma.def (Apptainer) and setup/Dockerfile (Docker), so both images are the same:
# COLMAP 4.2.1 with CUDA and the Caspar GPU bundle adjuster, ffmpeg, Node 22, Python 3.12 with torch 2.8
# and gsplat 1.5.3, COLMAP's image-retrieval index and offline weights for LPIPS, masks, OCR and OWLv2.
# GPUs: T4 (sm 75), A100 and A10 / RTX 30-40 / L40 (80), H100/H200 (90), B200 (100), RTX 50xx / RTX PRO (120).
# Not V100: Caspar needs sm 75, and the CUDA 12.8 torch wheels dropped Volta.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
JOBS="${BUILD_JOBS:-$(nproc)}"
ARCHS="75;80;90;100;120"

apt-get update
apt-get install -y --no-install-recommends git cmake ninja-build build-essential ffmpeg curl ca-certificates xz-utils \
    python3 python3-venv python3-dev libboost-program-options-dev libboost-graph-dev libboost-system-dev \
    libeigen3-dev libfreeimage-dev libmetis-dev libgoogle-glog-dev libgtest-dev libgmock-dev libsqlite3-dev \
    libglew-dev libflann-dev libceres-dev libcgal-dev libsuitesparse-dev libopenimageio-dev openimageio-tools \
    libopenexr-dev libcurl4-openssl-dev libssl-dev

# Ubuntu 24.04's OpenImageIO CMake config lists /usr/include/opencv4 without depending on OpenCV; CMake refuses a missing path.
mkdir -p /usr/include/opencv4
git clone --depth 1 --branch 4.2.1 https://github.com/colmap/colmap.git /tmp/colmap
# ONNX off: the pipeline uses SIFT only. GUI off: headless. Caspar: GPU bundle adjustment (--Mapper.ba_*_backend CASPAR).
cmake -S /tmp/colmap -B /tmp/colmap/build -GNinja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CUDA_ARCHITECTURES="$ARCHS" \
    -DLSD_ENABLED=OFF -DGUI_ENABLED=OFF -DONNX_ENABLED=OFF -DCASPAR_ENABLED=ON -DCMAKE_INSTALL_PREFIX=/opt/colmap
cmake --build /tmp/colmap/build -j "$JOBS"
cmake --install /tmp/colmap/build
mkdir -p /opt/notices
(cd /tmp/colmap && cp --parents COPYING.txt src/thirdparty/*/LICENSE* /opt/notices/)
rm -rf /tmp/colmap

curl -fsSL https://nodejs.org/dist/v22.12.0/node-v22.12.0-linux-x64.tar.xz | tar -xJ -C /opt
mv /opt/node-v22.12.0-linux-x64 /opt/node

python3 -m venv /opt/venv
/opt/venv/bin/pip install --no-cache-dir --upgrade pip setuptools wheel ninja
/opt/venv/bin/pip install --no-cache-dir torch==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cu128
/opt/venv/bin/pip install --no-cache-dir "numpy>=2.0" "opencv-python-headless>=4.10" "pillow>=10.1" imageio pycolmap==4.2.1 scipy rich \
    "torchmetrics[image]>=1.4" jaxtyping "onnxruntime>=1.20,<2"
# The RapidOCR wheel ships its ONNX models. Check the two the plan reader opens offline.
/opt/venv/bin/pip install --no-cache-dir --only-binary=rapidocr rapidocr==3.10.1
/opt/venv/bin/python -c 'from pathlib import Path; import rapidocr; root = Path(rapidocr.__file__).parent / "models"; assert all((root / name).is_file() for name in ("PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx"))'
git clone --recursive --depth 1 --branch v1.5.3 https://github.com/nerfstudio-project/gsplat.git /tmp/gsplat
TORCH_CUDA_ARCH_LIST="7.5;8.0;9.0;10.0;12.0+PTX" MAX_JOBS="$JOBS" /opt/venv/bin/pip install --no-cache-dir --no-build-isolation /tmp/gsplat
rm -rf /tmp/gsplat

mkdir -p /opt/cache/torch
TORCH_HOME=/opt/cache/torch /opt/venv/bin/python -c "import torchvision as tv; \
tv.models.detection.maskrcnn_resnet50_fpn_v2(weights='DEFAULT')"   # person masks (--people)
curl -fsSL -o /opt/cache/vocab_tree_faiss_flickr100K_words256K.bin \
    https://github.com/colmap/colmap/releases/download/3.11.1/vocab_tree_faiss_flickr100K_words256K.bin

/opt/venv/bin/pip install --no-cache-dir transformers==4.57.6
OWL=/opt/cache/owlv2
mkdir -p "$OWL"
OWL_URL=https://huggingface.co/google/owlv2-base-patch16-ensemble/resolve/cfd3195ba4ea9592eec887ded089f4c08eff231d
for file in README.md config.json model.safetensors preprocessor_config.json merges.txt vocab.json \
    added_tokens.json special_tokens_map.json tokenizer_config.json; do
    curl -fsSL --retry 3 "$OWL_URL/$file?download=true" -o "$OWL/$file"
done
echo "e1e130b9e404cf91a75ad45644c1da9d7fa5284085eecc864266a6923efb99e7  $OWL/model.safetensors" | sha256sum -c -
curl -fsSL https://www.apache.org/licenses/LICENSE-2.0.txt -o "$OWL/LICENSE"
du -sh "$OWL"

# Exercise the same local files as --detect-places without needing a GPU or network.
/opt/venv/bin/python - <<'PY'
from transformers import Owlv2ForObjectDetection, Owlv2Processor

Owlv2Processor.from_pretrained("/opt/cache/owlv2", local_files_only=True, use_fast=False)
Owlv2ForObjectDetection.from_pretrained("/opt/cache/owlv2", local_files_only=True)
PY
/opt/venv/bin/pip check
/opt/venv/bin/pip list --format=freeze > /opt/notices/python.txt
dpkg-query -W > /opt/notices/ubuntu.txt

apt-get clean
rm -rf /var/lib/apt/lists/* /root/.cache
