# Build llama-cpp-python for CPU only. Leave compilers and package caches behind.
ARG PYTHON_BASE=python:3.11.15-slim-bookworm@sha256:d29f48a31a8b408ed19272ca1e7b10ebae13b240a27e862d3d4217c528e2e0c3
FROM ${PYTHON_BASE} AS builder
WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake ninja-build \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.lock .
RUN python -m venv /opt/runtime \
    && CMAKE_ARGS="-DGGML_NATIVE=OFF -DGGML_CUDA=OFF" CMAKE_BUILD_PARALLEL_LEVEL=2 \
        /opt/runtime/bin/python -m pip install --no-cache-dir -r requirements.lock \
    && /opt/runtime/bin/python -m pip check

FROM ${PYTHON_BASE}
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libstdc++6 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 recall \
    && useradd --uid 10001 --gid recall --home-dir /data --no-create-home --shell /usr/sbin/nologin recall \
    && install -d -m 0700 -o recall -g recall /data
COPY --from=builder /opt/runtime /opt/runtime
WORKDIR /app
COPY *.py ./
COPY studio/ ./studio/
COPY adapters/ ./adapters/
COPY mac/codex_setup.py ./mac/
COPY scripts/prepare_model.py scripts/studio.py ./scripts/
RUN chmod -R a+rX /app
ENV HOME=/data PATH=/opt/runtime/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    RECALL_PROFILE=/data RECALL_HOME=/data/Recall/data RECALL_PORT=19745 RECALL_CONTAINER=1 \
    RECALL_MODEL=/data/models/bge-small-zh-v1.5-f16.gguf
USER recall
RUN python -c 'import sqlite3, llama_cpp, recall; sqlite3.connect(":memory:").execute("CREATE VIRTUAL TABLE t USING fts5(s)")'
EXPOSE 19745
HEALTHCHECK --interval=5s --timeout=4s --start-period=5m --retries=6 CMD ["python","scripts/studio.py","--health"]
CMD ["sh","-c","python scripts/prepare_model.py && exec python recall.py serve"]
