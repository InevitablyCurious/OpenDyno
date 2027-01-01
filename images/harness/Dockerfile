# syntax=docker/dockerfile:1.7

# ── HARNESS LAYER ───────────────────────────────────────────────────────────
# Per-version harness on top of the clean box (images/box/Dockerfile):
#   opencode  → @opencode/cli@<VERSION> + @ai-sdk/openai-compatible@3.0.40,
#               /etc/xdg/opencode/opencode.json (shell = supervised-shell.js)
#   pi        → @earendil-works/pi-coding-agent@<VERSION> (--ignore-scripts),
#               /home/worker/.pi/agent, PI_OFFLINE=1
# Every build is checksum-verified BEFORE anything is installed: the npm
# registry's dist.integrity for NPM_SPEC must equal NPM_CHECKSUM.
#
# The ARGs MUST precede the first FROM so FROM ${BOX_IMAGE} can see them; they
# are redeclared after FROM to be visible inside the stage.
ARG BOX_IMAGE=opendyno-box:v1
ARG HARNESS=opencode
ARG VERSION=2.7.0
ARG NPM_SPEC=@opencode/cli@2.7.0
ARG NPM_CHECKSUM=
ARG INSTALL_COMMIT=
ARG INSTALL_CHECKSUM=

FROM ${BOX_IMAGE}

USER root

ARG HARNESS
ARG VERSION
ARG NPM_SPEC
ARG NPM_CHECKSUM
ARG INSTALL_COMMIT
ARG INSTALL_CHECKSUM

COPY hermes-install.sh /tmp/hermes-install.sh
COPY hermes-driver.mjs /opt/bench/hermes-driver.mjs

RUN set -eux; \
    if [ "${HARNESS}" = "hermes" ]; then exit 0; fi; \
    [ "$(npm view "${NPM_SPEC}" dist.integrity)" = "${NPM_CHECKSUM}" ] || { echo "npm integrity mismatch for ${NPM_SPEC}"; exit 1; }; \
    case "${HARNESS}" in \
      opencode) \
        npm i -g "@opencode/cli@${VERSION}"; \
        npm i -g "@ai-sdk/openai-compatible@3.0.40"; \
        opencode --version; \
        ;; \
      pi) \
        npm i -g --ignore-scripts "@earendil-works/pi-coding-agent@${VERSION}"; \
        mkdir -p /home/worker/.pi/agent; \
        EXT_DIR="$(npm root -g)/@earendil-works/pi-coding-agent/examples/extensions/subagent"; \
        cp -R "$EXT_DIR" /opt/bench/pi-subagent-extension; \
        ;; \
      *) \
        echo "unknown harness: ${HARNESS}"; \
        exit 1; \
        ;; \
    esac

# opencode image-level config (opencode harness only). The config carries no
# plugin of its own; the shell is the box's supervised-shell.js.
# NOTE: the heredoc must end the RUN instruction, so the guard runs first.
RUN set -eux; \
    if [ "${HARNESS}" != "opencode" ]; then exit 0; fi; \
    node - <<'NODE'
const fs = require("node:fs")
const config = {
  $schema: "https://opencode.ai/config.json",
  shell: "/opt/bench/supervised-shell.js",
}
fs.mkdirSync("/etc/xdg/opencode", { recursive: true })
fs.writeFileSync("/etc/xdg/opencode/opencode.json", `${JSON.stringify(config, null, 2)}\n`, "utf8")
NODE

RUN set -eux; \
    if [ "${HARNESS}" = "opencode" ]; then \
      chmod 0666 /etc/xdg/opencode/opencode.json; \
    fi; \
    if [ "${HARNESS}" = "hermes" ]; then \
      chmod 0755 /opt/bench/hermes-driver.mjs; \
    fi; \
    chown -R 1000:1000 /home/worker

RUN set -eux; \
    if [ "${HARNESS}" != "hermes" ]; then exit 0; fi; \
    apt-get update && apt-get install -y --no-install-recommends libatomic1 xz-utils && rm -rf /var/lib/apt/lists/*

RUN set -eux; \
    if [ "${HARNESS}" != "hermes" ]; then exit 0; fi; \
    echo "${INSTALL_CHECKSUM}  /tmp/hermes-install.sh" | shasum -a 256 -c -

# Hermes's install HOME lives OUTSIDE the cell's tmpfs /home/worker: the cell
# mounts --tmpfs /home/worker (mode=1777), which masks anything baked under it.
# The installer puts its program/tools/installs and the launcher shim under
# $HOME/.hermes and $HOME/.local/bin; XDG dirs are redirected too so uv's
# Python does not land under /home/worker either. The cell's isolated
# HERMES_HOME stays at /home/worker/hermes (tmpfs, fresh per run) and symlinks
# its installs to /opt/bench/hermes/.hermes/installs for reading.
# /opt/bench is read-only at run time (--read-only), but Hermes still takes
# PM locks and leases under installs/<key> and runs as the host uid (not
# worker): the tree is made world-readable below and Hermes is started through
# /opt/bench/hermes/bin/hermes, which uses Hermes's HERMES_INSTALL_STATE_DIR
# sandbox mode to keep that state in the writable tmpfs home.
USER worker
RUN set -eux; \
    if [ "${HARNESS}" != "hermes" ]; then exit 0; fi; \
    export HOME=/opt/bench/hermes; \
    export XDG_CONFIG_HOME="${HOME}/.config"; \
    export XDG_DATA_HOME="${HOME}/.local/share"; \
    export XDG_CACHE_HOME="${HOME}/.cache"; \
    export XDG_STATE_HOME="${HOME}/.local/state"; \
    mkdir -p "${HOME}"; \
    export PATH="/opt/bench/hermes/.local/bin:${PATH}"; \
    bash /tmp/hermes-install.sh --commit "${INSTALL_COMMIT}" --non-interactive --skip-browser --skip-computer-use --no-gateway-service && hermes --version
USER root
RUN set -eux; \
    if [ "${HARNESS}" != "hermes" ]; then exit 0; fi; \
    rm -f /tmp/hermes-install.sh; \
    mkdir -p /opt/bench/hermes/bin
# A cell runs as the host uid (not worker) and mounts --read-only, so the
# install tree must be readable by every uid, and Hermes must keep its PM
# locks/leases in a writable state folder instead of the read-only installs.
RUN set -eux; \
    if [ "${HARNESS}" != "hermes" ]; then exit 0; fi; \
    cat > /opt/bench/hermes/bin/hermes <<'HERMES_LAUNCHER_EOF'
#!/bin/sh
# OpenDyno's Hermes launcher.
#
# A cell mounts --read-only and --tmpfs /home/worker, so the install tree
# under /opt/bench/hermes is read-only and Hermes cannot take the install
# locks and leases it keeps under installs/<key>. HERMES_INSTALL_STATE_DIR is
# Hermes's own mode for that: start on the prepared dependency environment and
# keep state in a writable folder (the cell's tmpfs HERMES_HOME).
venv=$(sed -n 's/.*"environment": *"\([^"]*\)".*/\1/p' \
    /opt/bench/hermes/.hermes/installs/*/facts.json | head -n 1)
if [ -z "$venv" ] || [ ! -x "$venv/bin/python" ]; then
    echo "hermes: no dependency environment is committed for this install" >&2
    exit 1
fi
if [ -z "${HERMES_INSTALL_STATE_DIR:-}" ]; then
    HERMES_INSTALL_STATE_DIR="${HERMES_HOME:-${HOME:-/tmp}}/install-state"
    export HERMES_INSTALL_STATE_DIR
fi
mkdir -p "$HERMES_INSTALL_STATE_DIR" 2>/dev/null || true
exec "$venv/bin/python" /opt/bench/hermes/bin/hermes_main.py "$@"
HERMES_LAUNCHER_EOF
RUN set -eux; \
    if [ "${HARNESS}" != "hermes" ]; then exit 0; fi; \
    cat > /opt/bench/hermes/bin/hermes_main.py <<'HERMES_MAIN_EOF'
"""Hermes's CLI on its prepared dependency environment (see bin/hermes)."""

import sys

# The agent checkout goes first on sys.path so the CLI resolves its project
# root (and version) from the checkout, not from the venv's editable copy.
sys.path.insert(0, "/opt/bench/hermes/.hermes/hermes-agent")

from hermes_cli.main import main  # noqa: E402

sys.exit(main())
HERMES_MAIN_EOF
RUN set -eux; \
    if [ "${HARNESS}" != "hermes" ]; then exit 0; fi; \
    chmod 0755 /opt/bench/hermes/bin/hermes; \
    chmod 0644 /opt/bench/hermes/bin/hermes_main.py; \
    chmod -R a+rX /opt/bench/hermes

# Harness env. Dockerfile ENV cannot branch on an ARG, so each harness's vars
# are set unconditionally; the other harness's vars are inert (PI_OFFLINE only
# concerns pi; the runner passes its own absolute OPENCODE_CONFIG at run time).
ENV OPENCODE_CONFIG_DIR=/etc/xdg/opencode \
    OPENCODE_CONFIG=/etc/xdg/opencode/opencode.json \
    PI_OFFLINE=1 \
    PATH="/opt/bench/hermes/bin:/opt/bench/hermes/.local/bin:${PATH}"

# ── SOURCE DIGEST ───────────────────────────────────────────────────────────
# What this image was built FROM, so freshness can be asked as a content
# question (timestamps cannot answer it: a content-identical rebuild keeps the
# same image id and its original .Created).
#
# Last instruction on purpose: a label layer is free and busts nothing above it.
ARG BENCH_HARNESS_SOURCE_DIGEST=unset
LABEL bench.harness.source_digest=$BENCH_HARNESS_SOURCE_DIGEST

WORKDIR /work
USER worker
