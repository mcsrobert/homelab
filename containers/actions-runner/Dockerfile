FROM ghcr.io/home-operations/actions-runner:2.339.1@sha256:134b7ee276b3f4aa1dc2b5284355605110fea03d3517a21d9b14838b1e52a1dc

LABEL org.opencontainers.image.source=https://github.com/mcsrobert/homelab

# Home Assistant's pymicro-vad and pyspeex-noise have no ARM64 wheels, so installing them compiles C++.
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends g++ \
    && rm -rf /var/lib/apt/lists/*
USER runner
