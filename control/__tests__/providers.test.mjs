// PROVIDERS — reading a provider's own list, what "+" adds, and keys in .env.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { addModel, addProvider, cleanAddress, forgetLists, modelRow, readModels, readProviders, removeOwn } from "../providers.mjs";
import { keyNames, keySource, readKey, writeKey } from "../env-file.mjs";

async function inBench(run) {
  const benchRoot = mkdtempSync(join(tmpdir(), "providers-"));
  mkdirSync(join(benchRoot, "config"));
  writeFileSync(join(benchRoot, "config", "providers.json"), JSON.stringify({ providers: [{ id: "shipped", name: "Shipped", base_url: "http://127.0.0.1:9/v1", key: "SHIPPED_KEY" }] }));
  forgetLists();
  try { return await run({ benchRoot, env: {} }); } finally { rmSync(benchRoot, { recursive: true, force: true }); }
}

test("a model's row: size and prices as OpenRouter, OrcaRouter, a proxy and a bare local server state them", () => {
  assert.deepEqual(modelRow({
    id: "a/b", name: "A: B", context_length: 1000000, top_provider: { max_completion_tokens: 128000 }, supported_parameters: ["tools"],
    architecture: { output_modalities: ["text"] },
    pricing: { prompt: "0.000002", completion: "0.00001", input_cache_read: "0.0000001", input_cache_write: "0.0000025" },
  }), { id: "a/b", name: "A: B", context: 1000000, output: 128000, price: { in: 2, out: 10, cache_read: 0.1, cache_write: 2.5 } });
  assert.deepEqual(modelRow({ id: "q", context_length: 262144, max_output_tokens: 32768 }), {
    id: "q", name: "q", context: 262144, output: 32768, price: { in: null, out: null, cache_read: null, cache_write: null },
  });
  assert.equal(modelRow({ id: "v", max_model_len: 4096 }).context, 4096);
  assert.equal(modelRow({ id: "l" }).context, null, "not stated is not known");
  assert.equal(modelRow({ id: "auto", pricing: { prompt: "-1", completion: "-1" } }).price.in, null, "a price that depends is not known");
  assert.equal(modelRow({ id: "free", pricing: { prompt: "0", completion: "0" } }).price.in, 0, "free is a price");
});

test("a model that can't call tools or doesn't answer in text is left out; one that says nothing stays", () => {
  assert.equal(modelRow({ id: "x", supported_parameters: ["temperature"] }), null);
  assert.equal(modelRow({ id: "x", architecture: { output_modalities: ["image"] } }), null);
  assert.equal(modelRow({ id: "x", endpoint_capabilities: ["embedding"] }), null);
  assert.equal(modelRow({}), null);
  assert.ok(modelRow({ id: "x", supported_parameters: [] }));
});

test("addresses: what people paste becomes the endpoint's base", () => {
  for (const [typed, base] of [
    ["http://localhost:11434/v1", "http://localhost:11434/v1"],
    [" https://openrouter.ai/api/v1/ ", "https://openrouter.ai/api/v1"],
    ["http://localhost:1234/v1/chat/completions", "http://localhost:1234/v1"],
    ["http://10.0.0.5:8000/v1/models", "http://10.0.0.5:8000/v1"],
  ]) assert.equal(cleanAddress(typed).base_url, base);
  for (const typed of ["", "localhost:11434", "ftp://x/v1", "http://me:pw@x/v1", "http://x/v1?key=1"]) assert.equal(cleanAddress(typed).ok, false, typed);
});

test("'+': own providers and models are kept, changed and taken off; shipped ones stay", async () => {
  const server = createServer((req, res) => {
    if (req.headers.authorization !== "Bearer k1") { res.statusCode = 401; return res.end("{}"); }
    res.end(JSON.stringify({ data: [{ id: "listed", context_length: 10, purpose: "bench" }, { id: "private", purpose: "mine" }] }));
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const base_url = `http://127.0.0.1:${server.address().port}/v1`;
  try {
    await inBench(async (o) => {
      assert.deepEqual(await addProvider({ name: "My Box", base_url, key: "BOX_KEY" }, o), { ok: true, provider: "my-box" });
      assert.match((await readModels("my-box", o)).error, /My Box doesn't accept the key BOX_KEY: it isn't set yet/);
      await writeKey("BOX_KEY", "k1", o);
      assert.deepEqual((await readModels("my-box", o)).models.map((m) => m.id), ["listed", "private"]);

      // A row someone typed in wins over the provider's own.
      assert.equal((await addModel({ provider: "my-box", id: "listed", context: "20", price: { in: "1", out: "" } }, o)).ok, true);
      const { models } = await readModels("my-box", o);
      assert.deepEqual(models.map((m) => [m.id, m.context, m.own]), [["listed", 20, true], ["private", null, false]]);
      assert.deepEqual(models[0].price, { in: 1, out: null, cache_read: null, cache_write: null });
      assert.match((await addModel({ provider: "my-box", id: "x" }, o)).reason, /context has to be typed in/);

      // Same name again = changed, not a second one; its models stay.
      await addProvider({ name: "My Box", base_url, key: "" }, o);
      const { providers } = await readProviders(o);
      assert.deepEqual(providers.map((p) => [p.id, p.key, p.own]), [["shipped", "SHIPPED_KEY", false], ["my-box", null, true]]);
      assert.equal((await addProvider({ name: "Shipped", base_url }, o)).ok, false);
      assert.equal((await addProvider({ name: "Custom", base_url }, o)).ok, false);

      assert.equal((await removeOwn({ provider: "my-box", model: "listed" }, o)).ok, true);
      assert.equal((await removeOwn({ provider: "my-box" }, o)).ok, true);
      assert.equal((await removeOwn({ provider: "shipped" }, o)).ok, false);
      assert.equal((await readProviders(o)).providers.length, 1);
    });
  } finally { server.close(); }
});

test("a provider can offer only some of its models (its `only` rule)", async () => {
  const server = createServer((_req, res) => res.end(JSON.stringify({ data: [{ id: "a", purpose: "bench" }, { id: "b", purpose: "daily" }] })));
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  try {
    await inBench(async (o) => {
      writeFileSync(join(o.benchRoot, "config", "providers.local.json"), JSON.stringify({ providers: [{ id: "p", name: "P", base_url: `http://127.0.0.1:${server.address().port}/v1`, only: { purpose: "bench" } }] }));
      assert.deepEqual((await readModels("p", o)).models.map((m) => m.id), ["a"]);
    });
  } finally { server.close(); }
});

test("a provider that is off: the reason in words, and the models typed in are still there", async () => {
  await inBench(async (o) => {
    await addModel({ provider: "shipped", id: "mine", context: 5 }, o);
    const list = await readModels("shipped", o);
    assert.match(list.error, /Shipped doesn't answer at http:\/\/127\.0\.0\.1:9\/v1\/models/);
    assert.deepEqual(list.models.map((m) => m.id), ["mine"]);
  });
});

test("keys: written into .env beside everything that was there, readable by the owner only", async () => {
  await inBench(async (o) => {
    const path = join(o.benchRoot, ".env");
    writeFileSync(path, "# my notes\nexport OLD_API_KEY='a b'\nBENCH_HELPERS=2\n", { mode: 0o644 });
    assert.equal((await writeKey("NEW_API_KEY", " sk-1 ", o)).ok, true);
    assert.equal((await writeKey("OLD_API_KEY", "sk-2", o)).ok, true);
    assert.equal(readFileSync(path, "utf8"), "# my notes\nOLD_API_KEY=sk-2\nBENCH_HELPERS=2\nNEW_API_KEY=sk-1\n");
    assert.equal(statSync(path).mode & 0o777, 0o600);
    assert.deepEqual(await keyNames(o), ["NEW_API_KEY", "OLD_API_KEY"]);
    assert.equal(await keySource("NEW_API_KEY", o), ".env");
    assert.equal(await keySource("NOBODY", o), null);
    for (const [name, key] of [["NEW_API_KEY", ""], ["NEW_API_KEY", "a b"], ["NEW_API_KEY", "a\nB=1"], ["NEW_API_KEY", "a$b"], ["bad name", "k"]]) {
      assert.equal((await writeKey(name, key, o)).ok, false, JSON.stringify([name, key]));
    }
    // One that is set in the environment wins, so writing .env would change nothing.
    const env = { NEW_API_KEY: "from-env" };
    assert.equal(await readKey("NEW_API_KEY", { ...o, env }), "from-env");
    assert.equal((await writeKey("NEW_API_KEY", "sk-3", { ...o, env })).code, "key_in_environment");
  });
});
