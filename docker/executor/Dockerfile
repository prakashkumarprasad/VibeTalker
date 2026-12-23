# Isolated execution image for VibeTalker generated code.
# Build once with:
#   docker build -t vibetalker-executor:latest docker/executor
FROM node:22-bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOME=/tmp \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8

RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 \
        python3-pip \
        default-jdk-headless \
        gcc \
        g++ \
        libc6-dev \
    && rm -rf /var/lib/apt/lists/* \
    && npm install --global typescript@5 \
    && python3 -m pip install --no-cache-dir --break-system-packages "pytest>=8,<10" \
    && groupadd --gid 10001 runner \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin runner \
    && mkdir -p /workspace /build /tmp \
    && chown -R 10001:10001 /workspace /build \
    && chmod 1777 /tmp

USER 10001:10001
WORKDIR /workspace

ENTRYPOINT []
CMD ["python3", "--version"]
