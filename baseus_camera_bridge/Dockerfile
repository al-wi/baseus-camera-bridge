ARG BUILD_FROM=ghcr.io/home-assistant/base-python:3.14-alpine3.24
FROM ${BUILD_FROM}

ARG TARGETARCH
ARG MEDIAMTX_VERSION=1.22.1

RUN apk add --no-cache ffmpeg \
 && case "${TARGETARCH}" in \
        amd64) a=amd64 ;; \
        arm64) a=arm64 ;; \
        *) echo "unsupported ${TARGETARCH}" && exit 1 ;; \
    esac \
 && curl -fsSL -o /tmp/mtx.tgz \
        "https://github.com/bluenviron/mediamtx/releases/download/v${MEDIAMTX_VERSION}/mediamtx_v${MEDIAMTX_VERSION}_linux_${a}.tar.gz" \
 && tar -xzf /tmp/mtx.tgz -C /usr/local/bin mediamtx \
 && rm /tmp/mtx.tgz \
 && /usr/local/bin/mediamtx --version

COPY pyproject.toml /opt/baseus/pyproject.toml
COPY src /opt/baseus/src
RUN pip install --no-cache-dir /opt/baseus

COPY rootfs /

HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8780/api/health || exit 1

LABEL org.opencontainers.image.title="Baseus Camera Bridge" \
      org.opencontainers.image.description="Live view and controls for Baseus Security cameras" \
      org.opencontainers.image.source="https://github.com/al-wi/baseus-camera-bridge" \
      org.opencontainers.image.licenses="MIT"
