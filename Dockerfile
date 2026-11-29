# Python image: API and worker share one source tree. AAB_ROLE selects the process.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    AAB_HOME=/data \
    AAB_DATABASE_URL=sqlite:////data/aab.db \
    AAB_MEDIA_DIR=/data/media \
    AAB_MODELS_DIR=/data/models

WORKDIR /app

# ffmpeg enables AAC chapter masters and ffprobe durations; the stdlib fallback still works
# without it. curl is used by scripts/setup_tts.sh in the optional `models` Compose service.
# poppler-utils provides pdftoppm/pdfinfo for scanned-PDF OCR; tesseract-ocr is the
# fast offline OCR engine (~0.5 s/page) used by AAB_OCR_PROVIDER=auto.
RUN apt-get update \
 && apt-get install -y --no-install-recommends bash ca-certificates curl ffmpeg poppler-utils \
      tesseract-ocr tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/*

COPY . /app

# dev is the lean default (fake speech still exercises the whole pipeline). Build with
# --build-arg AAB_PY_EXTRAS=kokoro,dev to bake real local TTS into the image.
ARG AAB_PY_EXTRAS=dev
RUN pip install --no-cache-dir -e "python[${AAB_PY_EXTRAS}]"

# GPU ONNX runtime: swap CPU `onnxruntime` for `onnxruntime-gpu` (the `tts-gpu` extra).
# This is a BUILD default of 1 so ONE image can serve both modes: `onnxruntime-gpu`
# exposes CUDA/TensorRT plus CPUExecutionProvider, so CPU-only hosts and `gpus: all`
# hosts run the same image and pick the device at runtime (`AAB_TTS_DEVICE`,
# compose.gpu.yaml). Set AAB_TTS_GPU=0 only for a slim CPU-only image. Requires NVIDIA
# drivers + NVIDIA Container Toolkit on the host when GPU is selected.
# Several packages pull CPU `onnxruntime`; removing it first avoids the two wheels
# shadowing each other, then `onnxruntime-gpu` provides the `onnxruntime` module.
ARG AAB_TTS_GPU=1
# Pin the CUDA 12 build of onnxruntime-gpu: the CUDA 13 wheels need `libcublas.so.13`,
# which is not published as a pip wheel yet. CUDA 12 apps run on CUDA 13 drivers.
ARG AAB_ONNXRUNTIME_GPU="onnxruntime-gpu>=1.20,<1.24"
RUN if [ "$AAB_TTS_GPU" = "1" ] || echo ",${AAB_PY_EXTRAS}," | grep -q ",tts-gpu,"; then \
      pip uninstall -y onnxruntime onnxruntime-gpu >/dev/null 2>&1 || true; \
      pip install --no-cache-dir "$AAB_ONNXRUNTIME_GPU" \
          nvidia-cublas-cu12 nvidia-cudnn-cu12 nvidia-cufft-cu12 \
          nvidia-curand-cu12 nvidia-cuda-runtime-cu12; \
      find /usr/local/lib/python3.12/site-packages/nvidia -maxdepth 2 -type d -name lib \
          > /etc/ld.so.conf.d/nvidia-pip.conf; \
      ldconfig; \
    fi

# Preserve the executable bit even when the source tree was checked out without it.
RUN chmod +x /app/scripts/docker-entrypoint.sh /app/scripts/setup_tts.sh \
 && useradd --uid 10001 --create-home --shell /bin/bash aab \
 && mkdir -p /data \
 && chown -R aab:aab /data /app

USER aab
EXPOSE 8000

ENTRYPOINT ["/app/scripts/docker-entrypoint.sh"]
