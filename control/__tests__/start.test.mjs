// START — the whole way of a start, against the real service: the preview, the token,
// the folder, what the harness is handed, and every refusal. The harness is a stand-in
// that writes down how it was called and stays alive for a moment.
import { after, before, test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createServer } from "node:http";
import { cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { BENCH } from "./_shared.mjs";

const PYTHON = `#!/bin/sh
case "$1" in
  *bench_compact_setting.py) cat > "$SPY/compact-card.json"; if [ -n "$COMPACT_ANSWER" ]; then echo "$COMPACT_ANSWER"; else echo '{"ok":true,"off":false,"pct":70}'; fi ;;
  *bench_helpers_setting.py) cat > /dev/null; case "\${BENCH_HELPERS:-off}" in off) echo '{"ok":true,"off":true,"value":null}' ;; *) echo "{\\"ok\\":true,\\"off\\":false,\\"value\\":$BENCH_HELPERS}" ;; esac ;;
  *run_cumulative.py)
    n=$(ls "$SPY" | grep -c argv); for a in "$@"; do echo "$a"; done > "$SPY/argv-$n"; env | grep ^BENCH_ | sort > "$SPY/env-$n"
    [ -n "$DIES" ] && { echo "usage: nope" >&2; exit 2; }
    sleep 5 ;;
esac
`;

let root, spy, base, provider, service;
const freePort = () => new Promise((r) => { const s = createServer(); s.listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => r(port)); }); });

async function serve(env = {}) {
  const port = await freePort();
  const child = spawn(process.execPath, [join(BENCH, "control", "server.mjs"), "--port", String(port), "--bench-root", root], {
    env: { PATH: process.env.PATH, HOME: root, BENCH_CONTROL_PYTHON: join(root, "fakepy"), BENCH_CONTROL_STARTUP_MS: "700", SPY: spy, ...env },
    stdio: "ignore",
  });
  const url = `http://127.0.0.1:${port}`;
  for (let i = 0; i < 100; i += 1) {
    if (await fetch(`${url}/api/providers`).then((r) => r.ok, () => false)) return { url, stop: () => child.kill("SIGTERM") };
    await new Promise((r) => setTimeout(r, 50));
  }
  throw new Error("the service did not come up");
}

const post = async (path, body, at = base) => {
  const res = await fetch(at + path, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
  return { status: res.status, ...(await res.json()) };
};
const custom = (over = {}) => ({ base_url: "http://localhost:11434/v1", id: "qwen3.6:35b", context: 131072, ...over });
const priced = { price: { in: 2, out: 10 } };

before(async () => {
  root = mkdtempSync(join(tmpdir(), "start-"));
  spy = join(root, "spy");
  mkdirSync(spy);
  mkdirSync(join(root, "config"));
  mkdirSync(join(root, "runs"));
  cpSync(join(BENCH, "config", "providers.json"), join(root, "config", "providers.json"));
  writeFileSync(join(root, "fakepy"), PYTHON, { mode: 0o755 });
  provider = createServer((req, res) => res.end(JSON.stringify({ data: [
    { id: "big/model", context_length: 1000, pricing: { prompt: "0.000002", completion: "0.00001" }, supported_parameters: ["tools"] },
    { id: "bare" },
  ] })));
  await new Promise((r) => provider.listen(0, "127.0.0.1", r));
  service = await serve();
  base = service.url;
  await post("/api/providers", { name: "Test Router", base_url: `http://127.0.0.1:${provider.address().port}/v1`, key: "TEST_API_KEY" });
});
after(() => { service?.stop(); provider?.close(); rmSync(root, { recursive: true, force: true }); });

const start = async (body, at) => post("/api/run/start", { ...body, confirm: (await post("/api/run/preview", body, at)).token }, at);

test("a custom API: preview says what will happen, the start does exactly that", async () => {
  const body = { model: custom(priced), spend_limit: 20 };
  const seen = await post("/api/run/preview", body);
  assert.equal(seen.ok, true);
  assert.match(seen.restatement, /^model: qwen3\.6:35b from localhost:11434 \(http:\/\/localhost:11434\/v1\)$/m);
  assert.match(seen.restatement, /^context: 131,072 tokens$/m);
  assert.match(seen.restatement, /^price per million tokens: in \$2, out \$10$/m);
  assert.match(seen.restatement, /^spend limit: the run stops at \$20$/m);

  const went = await post("/api/run/start", { ...body, confirm: seen.token });
  assert.equal(went.ok, true, JSON.stringify(went));
  // The colon in the name would end the path in a docker mount.
  assert.match(went.run_dir, /^\d+\/custom\/qwen3-6-35b\/run-1$/);
  assert.equal(went.run, `${went.run_dir}::0`);
  const dir = join(root, "runs", went.run_dir);
  const card = JSON.parse(readFileSync(join(dir, "model-card.json"), "utf8"));
  assert.deepEqual(card, {
    provider: "custom", provider_name: "localhost:11434", base_url: "http://localhost:11434/v1", key: null,
    model: "qwen3.6:35b", context: 131072, output: null, price: { in: 2, out: 10, cache_read: null, cache_write: null },
  });
  assert.deepEqual(JSON.parse(readFileSync(join(spy, "compact-card.json"), "utf8")), card, "the settings were read for this model");
  assert.deepEqual(readFileSync(join(spy, "argv-0"), "utf8").trim().split("\n"), [
    join(root, "scripts", "run_cumulative.py"),
    "--manifest", join(dir, "manifest.json"),
    "--model-card", join(dir, "model-card.json"),
    "--spend-limit", "20",
    "run", "--variant", "a",
  ]);
  const env = readFileSync(join(spy, "env-0"), "utf8");
  assert.match(env, /^BENCH_COMPACT_ABOVE=70$/m);
  assert.match(env, /^BENCH_HELPERS=off$/m);
  assert.match(env, /^BENCH_NOTICES=.*a-cell-\d{8}T\d{6}-s0000\.log/m);
});

test("the same model several times at once: each start gets its own folder and log", async () => {
  const body = { model: custom({ id: "twice" }) };
  const both = await Promise.all([start(body), start(body)]);
  assert.deepEqual(both.map((r) => r.run_dir.split("/").at(-1)).sort(), ["run-1", "run-2"]);
  assert.notEqual(both[0].log_path, both[1].log_path);
});

test("helpers: what a start asks for goes before .env, and .env is what the others get", async () => {
  const other = await serve({ BENCH_HELPERS: "2" });
  const ran = async (helpers, at) => {
    const n = readdirSync(spy).filter((f) => f.startsWith("env-")).length;
    const body = { model: custom({ id: `h-${helpers ?? "usual"}` }), helpers };
    const { restatement } = await post("/api/run/preview", body, at);
    assert.equal((await start(body, at)).ok, true);
    return [/^helpers: (.*)$/m.exec(restatement)[1], /^BENCH_HELPERS=(.*)$/m.exec(readFileSync(join(spy, `env-${n}`), "utf8"))[1]];
  };
  try {
    assert.equal((await fetch(`${base}/api/providers`).then((r) => r.json())).helpers, "off");
    assert.equal((await fetch(`${other.url}/api/providers`).then((r) => r.json())).helpers, "2");
    assert.deepEqual(await ran(3, base), ["up to 3 at once", "3"]);
    assert.deepEqual(await ran(undefined, other.url), ["up to 2 at once", "2"]);
    assert.deepEqual(await ran("off", other.url), ["off, the agent works alone", "off"]);
  } finally { other.stop(); }
});

test("Provider List: a key typed in lands in .env and never comes back", async () => {
  const body = { model: { provider: "test-router", id: "big/model" } };
  const without = await post("/api/run/preview", body);
  assert.equal(without.code, "key_missing");
  assert.match(without.reason, /Test Router needs a key: TEST_API_KEY/);

  const saved = await post("/api/keys", { name: "TEST_API_KEY", key: "sk-very-secret" });
  assert.deepEqual(saved, { status: 200, ok: true, name: "TEST_API_KEY", source: ".env" });
  assert.match(readFileSync(join(root, ".env"), "utf8"), /^TEST_API_KEY=sk-very-secret$/m);
  const list = await fetch(`${base}/api/providers`).then((r) => r.text());
  assert.ok(!list.includes("sk-very-secret"));
  assert.equal(JSON.parse(list).providers.find((p) => p.id === "test-router").key_source, ".env");

  const seen = await post("/api/run/preview", body);
  assert.equal(seen.ok, true);
  assert.ok(!JSON.stringify(seen).includes("sk-very-secret"));
  assert.deepEqual(seen.model_card.price, { in: 2, out: 10, cache_read: null, cache_write: null });
});

test("a model whose provider says nothing about its size: typed in once, kept", async () => {
  await post("/api/keys", { name: "TEST_API_KEY", key: "sk-x" });
  const model = { provider: "test-router", id: "bare" };
  assert.equal((await post("/api/run/preview", { model })).code, "context");
  assert.equal((await post("/api/models", { ...model, context: 32768 })).ok, true);
  assert.equal((await post("/api/run/preview", { model })).model_card.context, 32768);
});

test("refusals: each says in words what is wrong, and nothing is left behind", async () => {
  const before = readdirSync(join(root, "runs"), { recursive: true }).length;
  const cases = [
    [{}, "model", /model name is missing/],
    [{ model: custom({ base_url: "localhost:11434" }) }, "address", /starts with http/],
    [{ model: custom({ context: null }) }, "context", /how many tokens/],
    [{ model: custom({ key: "MY_KEY" }) }, "key_missing", /MY_KEY is not set yet/],
    [{ model: custom(), spend_limit: 5 }, "spend_limit", /needs the model's price/],
    [{ model: custom(priced), spend_limit: "a lot" }, "spend_limit", /dollars above 0/],
    [{ model: custom(), harness: "pi" }, "harness_unknown", /can't be used yet/],
    [{ model: custom(), helpers: 9 }, "helpers", /from 1 to 8, or off/],
    [{ model: custom(), helpers: "many" }, "helpers", /from 1 to 8, or off/],
    [{ model: custom(), tools: "~/my-loop" }, "tools_unsupported", /can't be used yet/],
    [{ model: { provider: "nobody", id: "m" } }, "provider_unknown", /no provider "nobody"/],
  ];
  for (const [body, code, words] of cases) {
    for (const path of ["/api/run/preview", "/api/run/start"]) {
      const out = await post(path, body);
      assert.equal(out.ok, false, `${path} ${JSON.stringify(body)}`);
      assert.equal(out.code, code);
      assert.match(out.reason, words);
    }
  }
  assert.equal(readdirSync(join(root, "runs"), { recursive: true }).length, before);
});

test("the token belongs to what was shown: any change refuses the start", async () => {
  const body = { model: custom(priced), spend_limit: 20 };
  const { token } = await post("/api/run/preview", body);
  for (const changed of [
    { ...body, spend_limit: 21 }, { ...body, spend_limit: null }, { ...body, helpers: 3 },
    { ...body, model: custom({ ...priced, context: 1000 }) }, { ...body, model: custom({ price: { in: 2, out: 11 } }) },
    { ...body, model: custom({ ...priced, base_url: "http://localhost:1234/v1" }) }, { ...body, model: custom({ ...priced, id: "other" }) },
  ]) {
    assert.equal((await post("/api/run/start", { ...changed, confirm: token })).code, "bad_confirmation", JSON.stringify(changed));
  }
  assert.equal((await post("/api/run/start", body)).code, "bad_confirmation", "no token, no start");
});

test("a harness that can't do what the settings ask: shown in the preview, refused at the start", async () => {
  const other = await serve({ COMPACT_ANSWER: JSON.stringify({ ok: true, off: false, pct: 70, blocked: true, refusals: [{ item: "can_compact", message: "it can't" }] }) });
  try {
    const body = { model: custom() };
    const seen = await post("/api/run/preview", body, other.url);
    assert.equal(seen.ok, true);
    assert.deepEqual(seen.refusals, [{ item: "can_compact", message: "it can't" }]);
    const out = await post("/api/run/start", { ...body, confirm: seen.token }, other.url);
    assert.equal(out.code, "harness_capability_missing");
    assert.match(out.reason, /can_compact: it can't/);
  } finally { other.stop(); }
});

test("a run that dies right after its start is said to have died, with the end of its log", async () => {
  const other = await serve({ DIES: "1" });
  try {
    const out = await start({ model: custom({ id: "dies" }) }, other.url);
    assert.equal(out.code, "launch_crashed");
    assert.match(out.log_tail, /usage: nope/);
    assert.ok(existsSync(out.log_path), "its log stays");
  } finally { other.stop(); }
});
