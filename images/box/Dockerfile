# syntax=docker/dockerfile:1.7

# ── BOX LAYER ───────────────────────────────────────────────────────────────
# The clean box: generic job needs only — Node + git/curl/procps, Playwright +
# Chromium, the worker user + real XDG dirs under /home/worker, /work,
# /opt/bench and the three sidecar scripts. NO harness (no opencode, no pi, no
# opencode config): a per-version harness layer (images/harness/Dockerfile)
# stacks on top of this one, pinned and checksum-verified.
#
# Sidecar build-context seam: the sidecar files (egress-sidecar.js,
# loop-kill-scanner.cjs, supervised-shell.js) live in images/sidecar/, outside
# this build context. The dev build passes
#   --build-context sidecar=images/sidecar --build-arg SIDECAR_CONTEXT=sidecar
# A vanilla `docker build` omits both, so SIDECAR_CONTEXT defaults to the
# empty `no-sidecar` stage below (FROM ${ARG} AS stage workaround —
# COPY --from= does not expand variables).
#
# The ARG MUST precede the first FROM: an ARG declared after a FROM is scoped
# to that stage, so a later `FROM ${ARG}` sees it blank and the build fails.
ARG SIDECAR_CONTEXT=no-sidecar

FROM scratch AS no-sidecar
FROM ${SIDECAR_CONTEXT} AS sidecar-source

FROM node:22.23.4-bookworm-slim@sha256:de170b39439eb0e5a3444ad7d60b015614a381e10fecae2e30ec9e735122f38d

ARG PLAYWRIGHT_VERSION=1.64.1

ENV DEBIAN_FRONTEND=noninteractive \
    NPM_CONFIG_UPDATE_NOTIFIER=false \
    NPM_CONFIG_FETCH_RETRIES=0 \
    NPM_CONFIG_FETCH_TIMEOUT=5000 \
    NPM_CONFIG_FETCH_RETRY_MINTIMEOUT=1000 \
    NPM_CONFIG_FETCH_RETRY_MAXTIMEOUT=1000 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    XDG_CONFIG_HOME=/home/worker/.config \
    XDG_DATA_HOME=/home/worker/.local/share \
    XDG_CACHE_HOME=/home/worker/.cache \
    XDG_STATE_HOME=/home/worker/.local/state

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends git ca-certificates procps curl; \
    rm -rf /var/lib/apt/lists/*

# Shipped browser dep: the agent must never need to install chromium at
# runtime. Build-time apt as root is fine; browsers land in
# PLAYWRIGHT_BROWSERS_PATH and are made world-readable for the worker user.
RUN set -eux; \
    npm i -g "playwright@${PLAYWRIGHT_VERSION}"; \
    npx playwright install --with-deps chromium; \
    chmod -R a+rX /opt/ms-playwright; \
    rm -rf /var/lib/apt/lists/*

# Make globally installed packages require()-able from any cwd (e.g. agent
# scripts under /work): node's module search does not include the global
# root otherwise. No build-time dependency, so it sits after the cached
# browser layer.
ENV NODE_PATH=/usr/local/lib/node_modules

RUN set -eux; \
    if id -u worker >/dev/null 2>&1; then \
      :; \
    elif id -u node >/dev/null 2>&1 && [ "$(id -u node)" = "1000" ]; then \
      groupmod -n worker node; \
      usermod -l worker -d /home/worker -m node; \
    else \
      useradd --uid 1000 --create-home --shell /bin/bash worker; \
    fi; \
    mkdir -p /home/worker/.config /home/worker/.local/share /home/worker/.cache /home/worker/.local/state; \
    chown -R 1000:1000 /home/worker; \
    mkdir -p /work /opt/bench; \
    chown 1000:1000 /work /opt/bench; \
    chmod 0777 /work

# Sidecar scripts: staged from the sidecar build context, then the three
# proven files land in /opt/bench (the staging dir is removed).
COPY --from=sidecar-source / /opt/sidecar-context/

RUN set -eux; \
    cp /opt/sidecar-context/egress-sidecar.js /opt/bench/egress-sidecar.js; \
    cp /opt/sidecar-context/loop-kill-scanner.cjs /opt/bench/loop-kill-scanner.cjs; \
    cp /opt/sidecar-context/supervised-shell.js /opt/bench/supervised-shell.js; \
    chmod 0755 /opt/bench /opt/bench/egress-sidecar.js /opt/bench/loop-kill-scanner.cjs /opt/bench/supervised-shell.js; \
    rm -rf /opt/sidecar-context

# ── SOURCE DIGEST ───────────────────────────────────────────────────────────
# What this image was built FROM, so freshness can be asked as a content
# question (timestamps cannot answer it: a content-identical rebuild keeps the
# same image id and its original .Created).
#
# Last instruction on purpose: a label layer is free and busts nothing above it.
ARG BENCH_BOX_SOURCE_DIGEST=unset
LABEL bench.box.source_digest=$BENCH_BOX_SOURCE_DIGEST

WORKDIR /work
USER worker
