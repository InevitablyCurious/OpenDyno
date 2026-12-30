// Every program in this container with its version, one per line, sorted. harness/programs.py
// runs it with the container's own node; it says what counts and why.
"use strict";

const { createHash } = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

// The running system, and what programs leave behind while they work.
const SKIPPED = new Set(["/proc", "/sys", "/dev", "/run", "/tmp", "/root", "/var/cache", "/var/log"]);
// Where a program lands that no package manager brought.
const LOOSE = ["/usr/local/bin/", "/usr/local/sbin/", "/opt/bench/programs/"];
// Graphics for Intel chips, brought along on those computers only. Measured 2026-12-30:
// everything else is the same on an Apple and on an Intel computer.
const INTEL_ONLY = new Set(["libdrm-intel1", "libpciaccess0"]);
const PACKAGED = /\/(?:node_modules|dist-packages|site-packages)\//;

// Another root than the container's own, for a test.
const ROOT = process.argv[2] ?? "";
const lines = new Set([`node ${process.versions.node}`]);

const read = (file) => {
  try {
    return fs.readFileSync(ROOT + file, "utf8");
  } catch {
    return "";
  }
};

for (const entry of read("/var/lib/dpkg/status").split("\n\n")) {
  const of = (field) => new RegExp(`^${field}: (.+)$`, "m").exec(entry)?.[1];
  if (of("Status")?.endsWith(" installed") && !INTEL_ONLY.has(of("Package"))) {
    lines.add(`system ${of("Package")} ${of("Version")}`);
  }
}

function npm(file) {
  let about;
  try {
    about = JSON.parse(read(file));
  } catch {
    return;
  }
  // Made for one kind of chip: the package it belongs to names the same version.
  if (about?.name && about.version && !about.cpu) lines.add(`npm ${about.name} ${about.version}`);
}

function loose(file) {
  if (file === "/usr/local/bin/node" || !(fs.statSync(ROOT + file).mode & 0o111)) return;
  lines.add(`file ${file} ${createHash("sha256").update(fs.readFileSync(ROOT + file)).digest("hex")}`);
}

function walk(dir) {
  let entries;
  try {
    entries = fs.readdirSync(ROOT + dir, { withFileTypes: true });
  } catch {
    return; // not this user's to read
  }
  for (const entry of entries) {
    const at = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (SKIPPED.has(at)) continue;
      const python = /^(.+?)-([^-]+)\.(?:dist|egg)-info$/.exec(entry.name);
      if (python) lines.add(`python ${python[1].toLowerCase().replace(/[-_.]+/g, "-")} ${python[2]}`);
      const browser = dir === "/opt/ms-playwright" && /^(.+)-(\d+)$/.exec(entry.name);
      if (browser) lines.add(`browser ${browser[1]} ${browser[2]}`);
      walk(at);
    } else if (entry.isFile()) {
      if (entry.name === "package.json" && /\/node_modules\/(?:@[^/]+\/)?[^/]+$/.test(dir)) npm(at);
      else if (LOOSE.some((place) => at.startsWith(place)) && !PACKAGED.test(at)) loose(at);
    }
  }
}

walk("/");
process.stdout.write(`${[...lines].sort().join("\n")}\n`);
