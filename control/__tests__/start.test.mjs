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
  *check_setup.py) shift; case "$1" in --*) exec "$REAL_PY" "$REPO/scripts/check_setup.py" --root "$HOME" "$@" ;; *) exec "$NODE" "$HOME/check.mjs" "$@" ;; esac ;;
  *bench_helpers_setting.py)
    cat > /dev/null; case "$*" in *--setup-has-helpers*) usual=unlimited ;; *) usual=off ;; esac
    asked=\${BENCH_HELPERS:-$usual}; hfield=""; blocked=""
    case "$*" in *"--harness pi"*)
      hfield=',"harness":{"name":"pi","helpers_at_once":3}'
      if [ "$asked" = 4 ]; then blocked=',"blocked":true,"refusals":[{"item":"helpers","message":"pi allows at most 3 helpers at once, and the start asks for 4"}]'; fi ;;
    *"--harness hermes"*)
      hfield=',"harness":{"name":"hermes","helpers_at_once":10}' ;;
    esac
    if [ "$asked" = off ]; then printf '{"ok":true,"off":true,"value":null%s%s}\\n' "$hfield" "$blocked"
    else printf '{"ok":true,"off":false,"value":"%s"%s%s}\\n' "$asked" "$hfield" "$blocked"; fi ;;
  *run_cumulative.py)
    n=$(ls "$SPY" | grep -c argv); for a in "$@"; do echo "$a"; done > "$SPY/argv-$n"; env | grep ^BENCH_ | sort > "$SPY/env-$n"
    [ -n "$DIES" ] && { echo "$DIES" >&2; exit 2; }
    sleep 5 ;;
esac
`;

/** The check without its container: what the control plane knows is wrong is all that can be. */
const CHECK = `
import { execFileSync } from "node:child_process"; import { mkdirSync, writeFileSync } from "node:fs";
const [name, ...rest] = process.argv.slice(2); const lines = rest.filter((a) => a !== "--wrong");
const about = JSON.parse(execFileSync(process.env.REAL_PY, [process.env.REPO + "/scripts/check_setup.py", "--root", process.env.HOME, "--about", name]));
console.error("trying every part");
const result = { name, state: about.state, ready: !lines.length, when: "now", lines, notes: [], arrived: ["helper"] };
mkdirSync(process.env.HOME + "/data/setup-checks", { recursive: true }); writeFileSync(process.env.HOME + "/data/setup-checks/" + name + ".json", JSON.stringify(result));
console.log(JSON.stringify(result)); process.exit(lines.length ? 1 : 0);
`;

let root, spy, base, provider, service;
const freePort = () => new Promise((r) => { const s = createServer(); s.listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => r(port)); }); });

async function serve(env = {}) {
  const port = await freePort();
  const child = spawn(process.execPath, [join(BENCH, "control", "server.mjs"), "--port", String(port), "--bench-root", root], {
    env: { PATH: process.env.PATH, HOME: root, BENCH_CONTROL_PYTHON: join(root, "fakepy"), BENCH_CONTROL_STARTUP_MS: "700", SPY: spy, REPO: BENCH, REAL_PY: join(BENCH, ".venv", "bin", "python"), NODE: process.execPath, ...env },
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
  mkdirSync(join(root, "harness"));
  mkdirSync(join(root, "runs"));
  cpSync(join(BENCH, "config", "providers.json"), join(root, "config", "providers.json"));
  // The start gate reads the proven harnesses from the registry under the bench root.
  cpSync(join(BENCH, "harness", "harness_versions.py"), join(root, "harness", "harness_versions.py"));
  writeFileSync(join(root, "fakepy"), PYTHON, { mode: 0o755 });
  writeFileSync(join(root, "check.mjs"), CHECK);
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
    "--harness", "opencode",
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
    assert.deepEqual(await ran("Unlimited", other.url), ["as many at once as the agent starts", "unlimited"]);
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
    [{ model: custom(), spend_limit: 5 }, "spend_limit", /needs the price of qwen3\.6:35b/],
    [{ model: custom(priced), spend_limit: "a lot" }, "spend_limit", /dollars above 0/],
    [{ model: custom(), harness: "nobody" }, "harness_unknown", /can't be used yet/],
    [{ model: custom(), helpers: 9 }, "helpers", /from 1 to 8, unlimited, or off/],
    [{ model: custom(), helpers: "many" }, "helpers", /from 1 to 8, unlimited, or off/],
    [{ model: custom(), tools: "~/my-loop" }, "setup_problem", /name one folder in setups/],
    [{ model: custom(), tools: "nobody" }, "setup_problem", /there is no setup nobody/],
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
  for (const [last, said] of [["usage: nope", /ended \d+ms after its start/], ["x\nValueError: This save can't be resumed: why.", /^This save can't be resumed: why\.$/]]) {
    const other = await serve({ DIES: last });
    try {
      const out = await start({ model: custom({ id: "dies" }) }, other.url);
      assert.equal(out.code, "launch_crashed");
      assert.match(out.reason, said);
      assert.ok(out.log_tail.includes(last));
      assert.ok(existsSync(out.log_path), "its log stays");
    } finally { other.stop(); }
  }
});

// ── with somebody's tools ───────────────────────────────────────────────────

/** A setup like the example, with this .env. */
function setup(name, env, harness = "opencode") {
  cpSync(join(BENCH, "setups", "examples", harness), join(root, "setups", name), { recursive: true });
  writeFileSync(join(root, "setups", name, ".env"), env);
}
const listed = async (name) => (await fetch(`${base}/api/setups`).then((r) => r.json())).setups.find((s) => s.name === name);
async function checked(name) {
  assert.equal((await post("/api/setups/check", { name })).ok, true);
  for (let i = 0; i < 200; i += 1) {
    const s = await listed(name);
    if (!s.checking) return s.check;
    await new Promise((r) => setTimeout(r, 50));
  }
  throw new Error("the check never ended");
}

test("a setup: helpers run on their own models, and it starts only as it was checked", async () => {
  await post("/api/keys", { name: "TEST_API_KEY", key: "sk-x" });
  setup("my-loop", "GATHER_MODEL=test-router/big/model\n");
  const body = { model: custom(priced), tools: "my-loop", spend_limit: 5 };
  const seen = await post("/api/run/preview", body);
  assert.match(seen.restatement, /^tools: my-loop\n  gather runs on test-router\/big\/model\nspend limit/m);
  assert.match(seen.restatement, /^helpers: as many at once as the agent starts$/m);
  assert.equal((await listed("my-loop")).usual_helpers, "unlimited", "and that is what stands on the screen");
  assert.equal((await start(body)).code, "setup_unchecked");

  assert.deepEqual(await checked("my-loop").then((c) => [c.ready, c.holds]), [true, true]);
  const n = readdirSync(spy).filter((f) => f.startsWith("argv-")).length;
  const went = await start(body);
  assert.equal(went.ok, true, JSON.stringify(went));
  const dir = join(root, "runs", went.run_dir);
  const argv = readFileSync(join(spy, `argv-${n}`), "utf8");
  assert.ok(argv.includes(`--setup\nmy-loop\n--model-cards\n${join(dir, "model-cards.json")}\n`), argv);
  const { agents, cards } = JSON.parse(readFileSync(join(dir, "model-cards.json"), "utf8"));
  // By the names the harness knows them: that is what makes the model theirs.
  assert.deepEqual(agents, { gather: "test-router/big/model", implement: "custom/qwen3.6:35b" });
  assert.deepEqual(cards.map((c) => [c.provider, c.model, c.price.in]), [["test-router", "big/model", 2]]);

  // One more word in a file, and what was checked is no longer what would run.
  writeFileSync(join(root, "setups", "my-loop", "opencode-2.7.0", "AGENTS.md"), "other rules");
  assert.equal((await start(body)).code, "setup_unchecked");
});

test("a setup's own .env may bring the key, and no answer ever shows it", async () => {
  await post("/api/providers", { name: "Other", base_url: `http://127.0.0.1:${provider.address().port}/v1`, key: "OTHER_API_KEY" });
  setup("keyed", "GATHER_MODEL=other/big/model\n");
  const missing = await checked("keyed");
  assert.deepEqual([missing.ready, missing.lines], [false, ["GATHER_MODEL: Other needs a key: OTHER_API_KEY is not set yet"]]);
  setup("keyed", "GATHER_MODEL=other/big/model\nOTHER_API_KEY=sk-only-here\n");
  assert.equal((await checked("keyed")).ready, true);
  const seen = await post("/api/run/preview", { model: custom(), tools: "keyed" });
  assert.equal(seen.ok, true, seen.reason);
  for (const shown of [seen, await listed("keyed")]) assert.ok(!JSON.stringify(shown).includes("sk-only-here"));
});

test("a setup that doesn't fit: each reason in words, on the list and at the start", async () => {
  setup("ghost", "GATHER_MODEL=test-router/nobody\nIMPLEMENT_MODEL=small\n");
  setup("for-pi", "", "pi");
  setup("half", "");
  rmSync(join(root, "setups", "half", "install.sh"));
  const cases = [
    [{ tools: "ghost" }, "setup_models", /GATHER_MODEL: Test Router has no model "nobody"\nIMPLEMENT_MODEL: write it as provider\/model/],
    [{ tools: "for-pi" }, "setup_harness", /made for pi, and this start is on opencode/],
    [{ tools: "half" }, "setup_problem", /install\.sh is missing/],
  ];
  for (const [over, code, words] of cases) {
    const out = await post("/api/run/preview", { model: custom(), ...over });
    assert.equal(out.code, code, JSON.stringify(out));
    assert.match(out.reason, words);
  }
  assert.match((await listed("half")).problem, /install\.sh is missing/);
  assert.equal((await listed("examples")), undefined);
});

test("a Pi setup runs on harness pi, and an opencode setup is refused on harness pi", async () => {
  await post("/api/keys", { name: "TEST_API_KEY", key: "sk-x" });
  setup("my-pi", "GATHER_MODEL=test-router/big/model\nIMPLEMENT_MODEL=test-router/big/model\n", "pi");
  const body = { model: custom(priced), tools: "my-pi", harness: "pi", spend_limit: 5 };
  const seen = await post("/api/run/preview", body);
  assert.equal(seen.ok, true, JSON.stringify(seen));
  assert.match(seen.restatement, /harness: pi/);
  await checked("my-pi");
  const went = await start(body);
  assert.equal(went.ok, true, JSON.stringify(went));
  // An opencode setup cannot start on harness pi.
  setup("my-oc", "GATHER_MODEL=test-router/big/model\n");
  const bad = await post("/api/run/preview", { model: custom(), tools: "my-oc", harness: "pi" });
  assert.equal(bad.code, "setup_harness");
  assert.match(bad.reason, /made for opencode, and this start is on pi/);
});

test("a harness with its own helpers cap: unlimited names that limit in the preview", async () => {
  const body = { model: custom(), harness: "pi", helpers: "unlimited" };
  const seen = await post("/api/run/preview", body);
  assert.equal(seen.ok, true, JSON.stringify(seen));
  assert.match(seen.restatement, /^helpers: as many at once as the agent starts \(Pi's own limit: 3\)$/m);
});

test("a Pi start above its helpers cap is refused by name", async () => {
  const body = { model: custom(), harness: "pi", helpers: 4 };
  const seen = await post("/api/run/preview", body);
  assert.equal(seen.ok, true, JSON.stringify(seen));
  assert.match(seen.refusals[0].message, /allows at most 3 helpers at once/);
  const out = await post("/api/run/start", { ...body, confirm: seen.token });
  assert.equal(out.ok, false);
  assert.equal(out.code, "harness_capability_missing");
  assert.match(out.reason, /allows at most 3 helpers at once/);
});

test("Hermes is a real harness: listed with its version, previewed and started by name", async () => {
  const { harnesses } = await fetch(`${base}/api/providers`).then((r) => r.json());
  assert.deepEqual(harnesses.find((h) => h.id === "hermes"), { id: "hermes", name: "hermes", version: "1.1.2" });

  const body = { model: custom(), harness: "hermes" };
  const seen = await post("/api/run/preview", body);
  assert.equal(seen.ok, true, JSON.stringify(seen));
  assert.match(seen.restatement, /^harness: hermes$/m);

  const n = readdirSync(spy).filter((f) => f.startsWith("argv-")).length;
  const went = await start(body);
  assert.equal(went.ok, true, JSON.stringify(went));
  assert.ok(readFileSync(join(spy, `argv-${n}`), "utf8").includes("--harness\nhermes\n"));

  const capped = await post("/api/run/preview", { ...body, helpers: "unlimited" });
  assert.equal(capped.ok, true, JSON.stringify(capped));
  assert.match(capped.restatement, /^helpers: as many at once as the agent starts \(Hermes's own limit: 10\)$/m);
});
