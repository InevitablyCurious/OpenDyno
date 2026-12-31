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

FROM ${BOX_IMAGE}

USER root

ARG HARNESS
ARG VERSION
ARG NPM_SPEC
ARG NPM_CHECKSUM

RUN set -eux; \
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
    chown -R 1000:1000 /home/worker

# Harness env. Dockerfile ENV cannot branch on an ARG, so each harness's vars
# are set unconditionally; the other harness's vars are inert (PI_OFFLINE only
# concerns pi; the runner passes its own absolute OPENCODE_CONFIG at run time).
ENV OPENCODE_CONFIG_DIR=/etc/xdg/opencode \
    OPENCODE_CONFIG=/etc/xdg/opencode/opencode.json \
    PI_OFFLINE=1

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
