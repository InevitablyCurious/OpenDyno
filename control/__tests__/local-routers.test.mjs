// A model service of one's own (config/routers.local.json) is offered like any other:
// under its own router, with its own key. harness/local_routers.py reads the same file.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { cloudCatalog, readCloud, readCloudKey, resolveCloudModel } from "../cloud.mjs";
import { allRouters, readRouters, writeRouterKey } from "../routers.mjs";

const FILE = {
  mine: {
    label: "Mine",
    base_url: "https://models.example.com/v1",
    env_var: "MINE_API_KEY",
    models: { "acme/big-one": { id: "big-one", name: "Big One", limit: { context: 262144, output: 32768 } } },
  },
};

function bench(file = FILE) {
  const root = mkdtempSync(join(tmpdir(), "bench-routers-"));
  mkdirSync(join(root, "config"));
  const path = join(root, "routers.local.json");
  if (file) writeFileSync(path, typeof file === "string" ? file : JSON.stringify(file));
  return { root, env: { BENCH_ROUTERS_FILE: path, HOME: root } };
}

test("without the file there is the pinned router alone", () => {
  const { env } = bench(null);
  assert.deepEqual(allRouters(env).map((r) => r.id), ["orcarouter"]);
  assert.ok(cloudCatalog(env).every((m) => m.router === "orcarouter"));
});

test("its models are offered under its own slug", () => {
  const { env } = bench();
  const m = resolveCloudModel("acme/big-one", env);
  assert.equal(m.ok, true);
  assert.equal(m.router, "mine");
  assert.equal(m.slug, "mine/acme/big-one");
  assert.equal(m.context, 262144);
  assert.equal(resolveCloudModel("anthropic/claude-opus-5", env).router, "orcarouter");
});

test("its key is its own: one router's key starts no other's models", async () => {
  const { root, env } = bench();
  assert.equal((await readCloudKey({ benchRoot: root, env, router: "mine" })).present, false);
  const wrote = await writeRouterKey({ benchRoot: root, routerId: "mine", key: "secret-of-mine", env });
  assert.equal(wrote.ok, true);
  assert.equal((await readCloudKey({ benchRoot: root, env, router: "mine" })).present, true);
  assert.equal((await readCloudKey({ benchRoot: root, env })).present, false);
  const cloud = await readCloud({ benchRoot: root, env });
  assert.equal(cloud.can_start, true);
  assert.equal(cloud.models.find((m) => m.key === "acme/big-one").key_present, true);
  assert.equal(cloud.models.find((m) => m.key === "anthropic/claude-opus-5").key_present, false);
  assert.ok(!JSON.stringify([cloud, await readRouters({ benchRoot: root, env })]).includes("secret-of-mine"), "a key came out");
});

test("a file that can't be read is said, never skipped", () => {
  const { env } = bench("{ not json");
  assert.throws(() => allRouters(env), /not JSON/);
});
