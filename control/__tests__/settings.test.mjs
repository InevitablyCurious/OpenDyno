// THE TWO SETTINGS A START READS — when the context is cleaned up, and how many helpers
// may work at once — asked for exactly as a start asks: with the model's card, through
// the real Python reader.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import "./_shared.mjs";
import { readSettings } from "../routes/run.mjs";

const card = {
  provider: "local", provider_name: "Local", base_url: "http://localhost:1/v1", key: null, model: "some-model", context: 262144, output: null,
  price: { in: null, out: null, cache_read: null, cache_write: null },
};

/** The settings with this text as the .env. */
async function withEnv(text, asked) {
  const dir = mkdtempSync(join(tmpdir(), "settings-"));
  const names = ["BENCH_DOTENV", "BENCH_COMPACT_ABOVE", "BENCH_HELPERS"];
  const before = Object.fromEntries(names.map((k) => [k, process.env[k]]));
  for (const k of names) delete process.env[k];
  process.env.BENCH_DOTENV = join(dir, ".env");
  writeFileSync(process.env.BENCH_DOTENV, text);
  try {
    return await readSettings(card, asked);
  } finally {
    for (const [k, v] of Object.entries(before)) v === undefined ? delete process.env[k] : (process.env[k] = v);
    rmSync(dir, { recursive: true, force: true });
  }
}

test("nothing set: clean-up above 70% of this model's context, no helpers", async () => {
  const { compactSetting: c, helperSetting: h } = await withEnv("OTHER=1\n");
  assert.deepEqual([c.blocked, c.line_text, c.line_tokens, c.source], [false, "new phases, and above 70% of 262144", 183500, "default"], JSON.stringify(c.refusals));
  assert.deepEqual([h.ok, h.blocked, h.off, h.value, h.source], [true, false, true, null, "default"], JSON.stringify(h.refusals));
});

test(".env sets both, and turns both off", async () => {
  const set = await withEnv("BENCH_COMPACT_ABOVE=50\nBENCH_HELPERS=3\n");
  assert.deepEqual([set.compactSetting.line_text, set.compactSetting.source], ["new phases, and above 50% of 262144", ".env"]);
  assert.deepEqual([set.helperSetting.off, set.helperSetting.value, set.helperSetting.source], [false, 3, ".env"]);
  const off = await withEnv("BENCH_COMPACT_ABOVE=off\nBENCH_HELPERS=off\n");
  assert.deepEqual([off.compactSetting.off, off.compactSetting.blocked, off.helperSetting.off], [true, false, true]);
});

test("a value that makes no sense is refused by its own reason, never guessed", async () => {
  const bad = await withEnv("BENCH_COMPACT_ABOVE=200\nBENCH_HELPERS=nine\n");
  assert.equal(bad.compactSetting.ok, false);
  assert.match(bad.compactSetting.reason, /BENCH_COMPACT_ABOVE=200/);
  assert.match(bad.helperSetting.reason, /BENCH_HELPERS=nine.*whole number 1–8/);
});

test("what a start asks for goes before .env, for the helpers only", async () => {
  const three = await withEnv("BENCH_COMPACT_ABOVE=50\nBENCH_HELPERS=off\n", { helpers: "3" });
  assert.deepEqual([three.helperSetting.off, three.helperSetting.value, three.helperSetting.blocked], [false, 3, false]);
  assert.equal(three.compactSetting.line_text, "new phases, and above 50% of 262144");
  const none = await withEnv("BENCH_HELPERS=3\n", { helpers: "off" });
  assert.equal(none.helperSetting.off, true);
});
