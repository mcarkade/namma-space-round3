# The pipeline image for Docker with the NVIDIA container toolkit. Contents: setup/image.sh (shared with namma.def).
# Build from the repository root:  docker build -f setup/Dockerfile -t namma-space .
# Run:                             docker run --gpus all -v "$PWD:/work" -w /work namma-space python pipeline/run.py ...
FROM nvidia/cuda:12.8.1-devel-ubuntu24.04
COPY setup/image.sh /opt/image.sh
RUN bash /opt/image.sh
ENV PATH=/opt/colmap/bin:/opt/node/bin:/opt/venv/bin:$PATH \
    NAMMA_COLMAP=/opt/colmap/bin/colmap \
    NAMMA_VOCAB_TREE=/opt/cache/vocab_tree_faiss_flickr100K_words256K.bin \
    TORCH_HOME=/opt/cache/torch \
    LC_ALL=C.UTF-8
