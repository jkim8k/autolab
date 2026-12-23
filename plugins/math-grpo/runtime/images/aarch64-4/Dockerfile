FROM nvcr.io/nvidia/pytorch:25.11-py3@sha256:417cbf33f87b5378849df37983552cd1f8bc8b62fe1ceabe004de816a55dff21
COPY aarch64-image.lock /tmp/aarch64-image.lock
RUN pip install --no-cache-dir --no-deps --require-hashes -r /tmp/aarch64-image.lock && rm /tmp/aarch64-image.lock
# torch 2.10.0a0 nv25.11 rejects addmm(out_dtype=float32) with bf16 inputs; trl 1.20 gates it on torch>=2.8.
# Use trl's own fp32 fallback (acc.addmm_(a.float(), b.float())): the same fp32 accumulation.
RUN grep -c '^_MM_OUT_DTYPE = Version(torch.__version__) >= Version("2.8.0")$' /usr/local/lib/python3.12/dist-packages/trl/kernels/chunked_logprob.py && sed -i 's/^_MM_OUT_DTYPE = Version(torch.__version__) >= Version("2.8.0")$/_MM_OUT_DTYPE = False  # autolab b3: nv torch 2.10.0a0/' /usr/local/lib/python3.12/dist-packages/trl/kernels/chunked_logprob.py && grep -c '^_MM_OUT_DTYPE = False' /usr/local/lib/python3.12/dist-packages/trl/kernels/chunked_logprob.py
RUN python3 -c "import torch, transformers, trl, accelerate, datasets; print(torch.__version__, transformers.__version__, trl.__version__, accelerate.__version__, datasets.__version__)"
