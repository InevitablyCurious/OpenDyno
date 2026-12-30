// BENCH_HELPERS through its one Python resolver, asked for exactly as the board
// asks: with the short model name, through the real script, against a pretend
// proxy and a temp .env.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import "./_shared.mjs";
import { resolveHelpersSetting } from "../routes/run.mjs";

async function withProxy(run) {
  const row = { id: "some-model", purpose: "bench", context_length: 262144, max_output_tokens: 32768 };
  const server = createServer((_req, res) => {
    res.setHeader("content-type", "application/json");
    res.end(JSON.stringify({ data: [row] }));
  });
  await new Promise((done) => server.listen(0, "127.0.0.1", done));
  const dir = mkdtempSync(join(tmpdir(), "helpers-"));
  const dotenv = join(dir, ".env");
  const set = {
    BENCH_CONTROL_PROXY_URL: `http://127.0.0.1:${server.address().port}`,
    BENCH_PROXY_PURPOSE: "bench",
    BENCH_DOTENV: dotenv,
  };
  const before = Object.fromEntries(
    [...Object.keys(set), "BENCH_HELPERS", "BENCH_COMPACT_ABOVE"].map((k) => [k, process.env[k]]),
  );
  Object.assign(process.env, set);
  delete process.env.BENCH_HELPERS;
  delete process.env.BENCH_COMPACT_ABOVE;
  try {
    return await run((text) => writeFileSync(dotenv, text));
  } finally {
    for (const [k, v] of Object.entries(before)) v === undefined ? delete process.env[k] : (process.env[k] = v);
    server.close();
    rmSync(dir, { recursive: true, force: true });
  }
}

test("HELPERS: unset resolves off, .env sets the count and its source", async () => {
  await withProxy(async (env) => {
    env("OTHER=1\n");
    const byDefault = await resolveHelpersSetting({ kind: "local", model: "some-model" });
    assert.equal(byDefault.ok, true, JSON.stringify(byDefault));
    assert.deepEqual([byDefault.off, byDefault.value, byDefault.source], [true, null, "default"]);
    assert.equal(byDefault.blocked, false, JSON.stringify(byDefault.refusals));

    env("BENCH_HELPERS=3\n");
    const set = await resolveHelpersSetting({ kind: "local", model: "some-model" });
    assert.deepEqual([set.off, set.value, set.source], [false, 3, ".env"]);
    assert.equal(set.blocked, false, JSON.stringify(set.refusals));

    env("BENCH_HELPERS=off\n");
    const off = await resolveHelpersSetting({ kind: "local", model: "some-model" });
    assert.deepEqual([off.off, off.value, off.source], [true, null, ".env"]);
  });
});

test("HELPERS: an invalid value is refused by its own reason, never guessed", async () => {
  await withProxy(async (env) => {
    env("BENCH_HELPERS=nine\n");
    const bad = await resolveHelpersSetting({ kind: "local", model: "some-model" });
    assert.equal(bad.ok, false);
    assert.match(bad.reason, /BENCH_HELPERS=nine/);
    assert.match(bad.reason, /whole number 1–8/);
  });
});
