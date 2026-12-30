// KEYS IN .env — looked up by name, environment first: the same two places, in the
// same order, as harness/model_key.py, so the board never says "key set" for a
// run that can't find it. A key goes in and never comes out.

import { promises as fs } from "node:fs";
import { join } from "node:path";

/** What a key may be called; the start screen offers exactly these names. */
export const KEY_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;

function envPath(benchRoot, env = process.env) {
  return env.BENCH_DOTENV || join(benchRoot, ".env");
}

/** The lines of .env that set something: `{ name, value, index }`, first one wins. */
function settings(text) {
  const out = [];
  text.split("\n").forEach((raw, index) => {
    const line = raw.trim().replace(/^export\s+/, "");
    const eq = line.indexOf("=");
    if (!line || line.startsWith("#") || eq < 1) return;
    let value = line.slice(eq + 1).trim();
    if (value.length >= 2 && value[0] === value.at(-1) && `'"`.includes(value[0])) value = value.slice(1, -1);
    out.push({ name: line.slice(0, eq).trim(), value, index });
  });
  return out;
}

async function readText(path) {
  try {
    return await fs.readFile(path, "utf8");
  } catch (err) {
    if (err?.code === "ENOENT") return "";
    throw err;
  }
}

/** Where a key is set: "environment", ".env" or null. Never the key. */
export async function keySource(name, { benchRoot, env = process.env } = {}) {
  if (String(env[name] ?? "").trim()) return "environment";
  const found = settings(await readText(envPath(benchRoot, env))).find((s) => s.name === name);
  return found?.value ? ".env" : null;
}

/** The key itself, for a request this service sends to the key's own provider. */
export async function readKey(name, { benchRoot, env = process.env } = {}) {
  const fromEnv = String(env[name] ?? "").trim();
  if (fromEnv) return fromEnv;
  return settings(await readText(envPath(benchRoot, env))).find((s) => s.name === name)?.value || null;
}

/** The names in .env that look like keys, for the Custom API's list. */
export async function keyNames({ benchRoot, env = process.env } = {}) {
  const names = settings(await readText(envPath(benchRoot, env)))
    .filter((s) => s.value && KEY_NAME.test(s.name) && /(KEY|TOKEN)$/i.test(s.name))
    .map((s) => s.name);
  return [...new Set(names)].sort();
}

/**
 * Put one key into .env: its own line is replaced or added, every other line stays
 * as it is. Written whole beside the file, then swapped in, readable by its owner only.
 */
export async function writeKey(name, value, { benchRoot, env = process.env } = {}) {
  const key = String(value ?? "").trim();
  if (!KEY_NAME.test(String(name ?? ""))) {
    return { ok: false, code: "key_name", reason: "a key's name is letters, digits and _, like OPENROUTER_API_KEY" };
  }
  if (!key) return { ok: false, code: "key_empty", reason: "no key was typed in" };
  if (!/^[\x21-\x7e]+$/.test(key) || /["'$\\]/.test(key)) {
    return { ok: false, code: "key_malformed", reason: "that doesn't look like a key: it has a space, a quote, $ or \\ in it" };
  }
  if (String(env[name] ?? "").trim()) {
    return {
      ok: false,
      code: "key_in_environment",
      reason: `${name} is also set in the environment OpenDyno was started from, and that one wins. Change it there.`,
    };
  }
  const path = envPath(benchRoot, env);
  const text = await readText(path);
  const lines = text.split("\n");
  const at = settings(text).find((s) => s.name === name)?.index;
  if (at === undefined) {
    while (lines.length && !lines.at(-1).trim()) lines.pop();
    lines.push(`${name}=${key}`, "");
  } else {
    lines[at] = `${name}=${key}`;
  }
  const tmp = `${path}.${process.pid}.tmp`;
  await fs.writeFile(tmp, lines.join("\n"), { mode: 0o600 });
  await fs.rename(tmp, path);
  return { ok: true, name, source: ".env" };
}
