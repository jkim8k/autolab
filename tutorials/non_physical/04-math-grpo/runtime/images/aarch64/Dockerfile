FROM nvcr.io/nvidia/pytorch:25.11-py3@sha256:417cbf33f87b5378849df37983552cd1f8bc8b62fe1ceabe004de816a55dff21
COPY aarch64-image.lock /tmp/aarch64-image.lock
RUN pip install --no-cache-dir --no-deps --require-hashes -r /tmp/aarch64-image.lock && rm /tmp/aarch64-image.lock
RUN python3 -c "import torch, transformers, trl, accelerate, datasets; print(torch.__version__, transformers.__version__, trl.__version__, accelerate.__version__, datasets.__version__)"
