// The start screen's compaction line, asked for exactly as the board asks: with the
// short model name, through the real Python reader, against a pretend proxy. A check
// that only ever saw the full name let a version through that refused every run.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import "./_shared.mjs";
import { harnessModelName, resolveCompactSetting } from "../routes/run.mjs";

async function withProxy(run) {
  const row = { id: "some-model", purpose: "bench", context_length: 262144, max_output_tokens: 32768 };
  const server = createServer((_req, res) => {
    res.setHeader("content-type", "application/json");
    res.end(JSON.stringify({ data: [row] }));
  });
  await new Promise((done) => server.listen(0, "127.0.0.1", done));
  const dir = mkdtempSync(join(tmpdir(), "compact-"));
  const dotenv = join(dir, ".env");
  const set = { BENCH_CONTROL_PROXY_URL: `http://127.0.0.1:${server.address().port}`, BENCH_PROXY_PURPOSE: "bench", BENCH_DOTENV: dotenv };
  const before = Object.fromEntries([...Object.keys(set), "BENCH_COMPACT_ABOVE"].map((k) => [k, process.env[k]]));
  Object.assign(process.env, set);
  delete process.env.BENCH_COMPACT_ABOVE;
  try {
    return await run((text) => writeFileSync(dotenv, text));
  } finally {
    for (const [k, v] of Object.entries(before)) v === undefined ? delete process.env[k] : (process.env[k] = v);
    server.close();
    rmSync(dir, { recursive: true, force: true });
  }
}

test("COMPACT: the harness gets the model's full name, with its provider in front", () => {
  assert.equal(harnessModelName({ model: " some-model " }), "local-llm-proxy/some-model");
  assert.equal(harnessModelName({ kind: "cloud", model: "anthropic/claude-opus-5" }), "orcarouter/anthropic/claude-opus-5");
  assert.equal(harnessModelName({ kind: "cloud", model: "acme/nothing" }), "");
  assert.equal(harnessModelName({}), "");
});

test("COMPACT: a local model as the board names it is not refused, and .env sets its line", async () => {
  await withProxy(async (env) => {
    env("OTHER=1\n");
    const byDefault = await resolveCompactSetting({ kind: "local", model: "some-model" });
    assert.equal(byDefault.blocked, false, JSON.stringify(byDefault.refusals));
    assert.deepEqual(
      [byDefault.line_text, byDefault.line_tokens, byDefault.source],
      ["new phases, and above 70% of 262144", 183500, "default"],
    );
    env("BENCH_COMPACT_ABOVE=50\n");
    const set = await resolveCompactSetting({ kind: "local", model: "some-model" });
    assert.deepEqual([set.line_text, set.source], ["new phases, and above 50% of 262144", ".env"]);
    env("BENCH_COMPACT_ABOVE=off\n");
    const off = await resolveCompactSetting({ kind: "local", model: "some-model" });
    assert.deepEqual([off.off, off.blocked], [true, false]);
  });
});

test("COMPACT: a window that can't be read refuses the run and says so itself", async () => {
  await withProxy(async (env) => {
    env("");
    const s = await resolveCompactSetting({ kind: "local", model: "not-served" });
    assert.equal(s.blocked, true);
    assert.deepEqual(s.refusals.map((r) => r.item), ["window"]);
    assert.match(s.refusals[0].message, /context window can't be read/);
  });
});
