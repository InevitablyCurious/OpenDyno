// THE START SCREEN — what it shows, what it asks the control plane, and what it hands
// over. Driven through its own functions against a pretend control plane.
import { beforeEach, test } from "node:test";
import assert from "node:assert/strict";

import { closeStart, commandFor, isStartOpen, openStart, renderStart, startAct, startEnter, startEscape, startField } from "./panels/start.js";
import { renderResults, toggleResult } from "./panels/results.js";

const none = { in: null, out: null, cache_read: null, cache_write: null };
const MODELS = {
  router: [
    { id: "a/claude-sonnet", name: "A: Claude Sonnet", context: 1000000, output: 64000, price: { in: 2, out: 10, cache_read: 0.1, cache_write: 2.5 }, own: false },
    { id: "b/tiny", name: "Tiny", context: 262144, output: null, price: { in: 0.003, out: 0, cache_read: null, cache_write: null }, own: false },
  ],
  box: [{ id: "local-model", name: "local-model", context: null, output: null, price: none, own: false }],
};
let calls, providers, answers, setups;
let usual = "off";

beforeEach(async () => {
  calls = [];
  answers = {};
  setups = [];
  providers = [
    { id: "router", name: "Router", base_url: "https://r/v1", key: "ROUTER_API_KEY", key_source: null, own: false },
    { id: "box", name: "My Box", base_url: "http://localhost:1/v1", key: null, key_source: null, own: true },
  ];
  globalThis.fetch = async (path, opts) => {
    const body = opts?.body ? JSON.parse(opts.body) : null;
    calls.push([opts?.method ?? "GET", path, body]);
    const route = path.split("?")[0];
    const out = answers[route]?.(body)
      ?? (route === "/api/providers" && !body ? { ok: true, providers, key_names: ["MY_KEY"], harnesses: [{ id: "opencode", name: "opencode", version: "2.7.0" }, { id: "pi", name: "pi", version: "1.12.0" }, { id: "hermes", name: "hermes", version: "1.1.2" }], helpers: usual }
        : route === "/api/models" && !body ? { ok: true, models: MODELS[new URL(path, "http://x").searchParams.get("provider")] ?? [], error: null }
          : route === "/api/setups" ? { ok: true, setups }
          : route === "/api/challenges" ? { challenges: [{ id: "backgammon", name: "backgammon", ready: true }] }
            : { ok: true });
    return { ok: out.ok !== false, status: 200, json: async () => out };
  };
  closeStart();
  openStart();
  await settled();
  // What was chosen last stays chosen while the page is open; every test starts afresh.
  await click("harness", "opencode");
  await click("tab", "list");
  await type("provider", "box");
  await type("limit", "");
  for (const f of ["base_url", "id", "key", "context", "in", "out"]) await type(`custom.${f}`, "");
  calls = [];
});

const settled = () => new Promise((r) => setTimeout(r, 5));
const click = async (start, value) => { await startAct({ dataset: { start, value } }); await settled(); };
const type = async (field, value) => { startField({ dataset: { startField: field }, value }); await settled(); };
const screen = () => renderStart({}).replace(/\s+/g, " ");
const text = () => screen().replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");
const sent = (path) => calls.filter(([m, p]) => m === "POST" && p === path).map(([, , body]) => body);

test("it opens on the Provider List, on a provider that could start right away", async () => {
  assert.match(screen(), /aria-pressed="true" data-start="tab" data-value="list">Provider List</);
  assert.match(screen(), /<option value="box" selected>My Box</);
  assert.match(text(), /No key needed/);
  // Without a model there is nothing to start.
  assert.match(screen(), /class="st-go" data-start="go" disabled/);
});

test("no word of a baseline, a variant or a comparison", async () => {
  for (const tab of ["list", "custom"]) {
    await click("tab", tab);
    assert.doesNotMatch(text(), /baseline|variant|compare|average|\+ ?run|A\/B/i);
  }
});

test("choosing a model shows its size and prices; free and unknown are told apart", async () => {
  await type("provider", "router");
  await click("pick");
  await type("query", "claude son");
  assert.match(screen(), /data-value="a\/claude-sonnet"/);
  assert.doesNotMatch(screen(), /data-value="b\/tiny"/);
  const first = startEnter({ dataset: { startField: "query" } });
  await startAct(first);
  await type("query", "claude son"); // the browser's last word from the field that just went away
  assert.doesNotMatch(screen(), /data-start="model"/, "the list is closed once a model is chosen");
  assert.match(text(), /Context 1M In \$2\.00 Out \$10\.00 Cache read \$0\.10 Cache write \$2\.50/);
  await click("model", "b/tiny");
  assert.match(text(), /Context 262K In \$0\.003 Out free Cache read — Cache write —/);
});

test("a missing key is asked for right here, saved under its name, and never shown", async () => {
  await type("provider", "router");
  assert.match(text(), /Router needs a key/);
  assert.match(screen(), /type="password" data-start-field="key"/);
  await type("key", "sk-secret");
  providers[0].key_source = ".env";
  await click("save-key");
  assert.deepEqual(sent("/api/keys"), [{ name: "ROUTER_API_KEY", key: "sk-secret" }]);
  assert.match(text(), /✓ Key saved/);
  assert.doesNotMatch(screen(), /sk-secret/);
});

test("'+' provider: the key gets a name of its own, the new one is chosen", async () => {
  await click("add", "provider");
  await type("draft.name", "LM Studio");
  await type("draft.base_url", "http://localhost:1234/v1");
  await type("key", "k1");
  answers["/api/providers"] = (body) => (body ? { ok: true, provider: "lm-studio" } : null);
  providers.push({ id: "lm-studio", name: "LM Studio", base_url: "x", key: "LM_STUDIO_API_KEY", key_source: ".env", own: true });
  await click("save-provider");
  assert.deepEqual(sent("/api/providers"), [{ name: "LM Studio", base_url: "http://localhost:1234/v1", key: "LM_STUDIO_API_KEY" }]);
  assert.deepEqual(sent("/api/keys"), [{ name: "LM_STUDIO_API_KEY", key: "k1" }]);
  assert.match(screen(), /<option value="lm-studio" selected>/);
});

test("'+' model: size and prices go along as numbers, an empty price stays empty", async () => {
  await click("add", "model");
  await type("draft.id", "new-model");
  await type("draft.context", "32768");
  await type("draft.in", "0");
  answers["/api/models"] = (body) => (body ? { ok: true, provider: "box", model: "new-model" } : null);
  await click("save-model");
  assert.deepEqual(sent("/api/models"), [{ provider: "box", id: "new-model", context: 32768, price: { in: 0, out: null, cache_read: null, cache_write: null } }]);
});

test("a refusal stands on the screen in the server's words, and what was typed stays", async () => {
  await click("add", "provider");
  await type("draft.name", "X");
  answers["/api/providers"] = (body) => (body ? { ok: false, reason: "the address is missing" } : null);
  await click("save-provider");
  assert.match(screen(), /role="alert">the address is missing</);
  assert.match(screen(), /data-start-field="draft.name" value="X"/);
});

test("a listed model without a size: typed in once, saved, then started", async () => {
  await click("model", "local-model");
  assert.match(text(), /My Box doesn&#39;t say how big this model is\. Type it in once\./);
  await type("sizes.context", "131072");
  answers["/api/run/preview"] = () => ({ ok: true, token: "t" });
  answers["/api/preflight"] = () => ({ verdict: "go", checks: [{ status: "pass" }] });
  answers["/api/run/start"] = () => ({ ok: true, run: "t/p/m/run-1::0" });
  await click("go");
  assert.deepEqual(sent("/api/models"), [{ provider: "box", id: "local-model", context: 131072, price: none }]);
  assert.equal(sent("/api/run/start").length, 1);
});

test("harness: pi and Hermes are real choices; the start and the command say which", async () => {
  assert.match(screen(), /data-value="pi">pi 1\.12\.0</);
  const pi = /<button[^>]*data-value="pi"[^>]*>/.exec(screen());
  assert.ok(pi && !/disabled|not yet/.test(pi[0]), "pi is a harness that can be chosen today");
  assert.match(screen(), /data-value="hermes">hermes 1\.1\.2</);
  const hermes = /<button[^>]*data-value="hermes"[^>]*>/.exec(screen());
  assert.ok(hermes && !/disabled|not yet/.test(hermes[0]), "Hermes is a harness that can be chosen today");

  await withModel();
  await click("harness", "pi");
  answers["/api/run/preview"] = () => ({ ok: false, reason: "stop here" });
  await click("go");
  assert.equal(sent("/api/run/preview")[0].harness, "pi");
  await click("command");
  assert.match(text(), /HARNESS=pi /);

  await click("harness", "hermes");
  await click("go");
  assert.equal(sent("/api/run/preview")[1].harness, "hermes");
  await click("command");
  assert.match(text(), /HARNESS=hermes /);

  answers["/api/run/preview"] = () => ({ ok: true, token: "t" });
  answers["/api/preflight"] = () => ({ verdict: "go", checks: [] });
  answers["/api/run/start"] = () => ({ ok: true, run: "t/custom/m/run-1::0" });
  await click("harness", "pi");
  await click("go");
  assert.equal(sent("/api/run/start")[0].harness, "pi");
});

test("START: what was asked for in the preview is what is started, nothing more", async () => {
  await click("tab", "custom");
  await type("custom.base_url", " http://localhost:11434/v1 ");
  await type("custom.id", "qwen3.6:35b");
  await type("custom.context", "131072");
  await type("custom.in", "0.5");
  await type("custom.out", "2");
  await type("limit", "20");
  answers["/api/run/preview"] = () => ({ ok: true, token: "the-token" });
  answers["/api/preflight"] = () => ({ verdict: "go", checks: [{ status: "pass" }, { status: "pass" }] });
  answers["/api/run/start"] = () => ({ ok: true, run: "t/custom/q/run-1::0" });
  await click("go");
  const wanted = {
    model: { base_url: "http://localhost:11434/v1", id: "qwen3.6:35b", key: null, context: 131072, price: { in: 0.5, out: 2, cache_read: null, cache_write: null } },
    harness: "opencode",
    spend_limit: 20,
  };
  const [{ graderWorkerTarget, confirm, ...started }] = sent("/api/run/start");
  assert.deepEqual(started, wanted);
  assert.equal(confirm, "the-token");
  assert.deepEqual(sent("/api/preflight"), [{ model: wanted.model }]);
  assert.match(text(), /Checks 2 passed.*Start the run is going.*Agent ready its container is starting/);
  // The last two rows come from the board's own view of this run.
  const seen = renderStart({ by_cell: { "t/custom/q/run-1::0": { run: { session_id: "s", phase: "p" } } } });
  assert.equal(seen.match(/ck-row ck-pass/g).length, 4);
});

test("helpers at once: the usual number stands there until one is chosen, and only a choice is sent", async () => {
  const pressed = () => /aria-pressed="true" data-start="helpers" data-value="(\w+)"/.exec(screen())[1];
  usual = "2";
  openStart();
  await settled();
  usual = "off";
  assert.equal(pressed(), "2");
  await click("tab", "custom");
  await type("custom.base_url", "http://h/v1");
  await type("custom.id", "m");
  answers["/api/run/preview"] = () => ({ ok: false, reason: "stop here" });
  await click("go");
  await click("command");
  assert.match(text(), /make run URL=http:\/\/h\/v1 MODEL=m HARNESS=opencode /);
  await click("helpers", "4");
  assert.equal(pressed(), "4");
  await click("go");
  await click("command");
  assert.match(text(), /HARNESS=opencode HELPERS=4 /);
  await click("helpers", "off");
  await click("go");
  await click("helpers", "unlimited");
  await click("go");
  assert.deepEqual(sent("/api/run/preview").map((b) => b.helpers), [undefined, "4", "off", "unlimited"]);
  await click("command");
  assert.match(text(), /None 1 2 3 4 5 6 7 8 Unlimited .*HELPERS=unlimited /);
});

const READY = { ready: true, holds: true, lines: [], notes: [], arrived: ["`codegraph` with 4 tools", "helper `gather`"] };
const LOOP = { name: "my-loop", problem: null, harness: "opencode", helpers: [{ id: "gather" }], usual_helpers: "unlimited", check: READY, checking: null };
async function withModel() {
  await click("tab", "custom");
  await type("custom.base_url", "http://h/v1");
  await type("custom.id", "m");
}

test("tools: your folders stand there by name, with what is known about each", async () => {
  // Nothing in setups/ yet: the screen says where it goes.
  assert.match(screen(), /data-value="folder" disabled title="put one into setups\/ first/);
  setups = [LOOP, { ...LOOP, name: "for-pi", harness: "pi" }, { ...LOOP, name: "half", problem: "install.sh is missing", check: null }];
  openStart();
  await settled();
  assert.match(screen(), /data-value="for-pi" disabled title="made for pi"/);
  // A folder made for the other harness stays off until that harness is chosen.
  await click("harness", "pi");
  assert.match(screen(), /data-value="for-pi">for-pi</);
  assert.match(screen(), /data-value="my-loop" disabled title="made for opencode"/);
  await click("tools", "for-pi");
  assert.match(screen(), /aria-pressed="true" data-start="tools" data-value="for-pi"/);
  await click("harness", "opencode");
  assert.match(screen(), /data-value="for-pi" disabled title="made for pi"/);
  assert.match(screen(), /aria-pressed="true" data-start="tools" data-value=""/, "a tool made for the other harness is cleared");
  const pressed = () => /aria-pressed="true" data-start="helpers" data-value="(\w+)"/.exec(screen())[1];
  const before = pressed();
  await click("tools", "my-loop");
  assert.match(text(), /✓ Ready: codegraph with 4 tools, helper gather gather runs on the model above/);
  // A setup with helpers brings its own usual number; one that was chosen by hand stays.
  if (before !== "off") assert.equal(pressed(), before);
  setups = [{ ...LOOP, check: { ...READY, holds: false } }];
  openStart();
  await settled();
  assert.match(text(), /Changed since its last check\. START checks it first, or check again/);
  setups = [{ ...LOOP, check: { ...READY, ready: false, lines: ["its tool `x` doesn't start: no"] } }];
  openStart();
  await settled();
  assert.match(text(), /its tool `x` doesn&#39;t start: no|its tool `x` doesn't start: no/);
  setups = [{ ...LOOP, problem: "install.sh is missing" }];
  openStart();
  await settled();
  assert.match(text(), /install\.sh is missing/);
  await withModel();
  await click("command");
  assert.match(text(), /TOOLS=my-loop/);
  await click("tools", "");
  await click("command");
  assert.doesNotMatch(text(), /TOOLS=/);
});

test("START with a folder: one that isn't checked as it is now is checked first", async () => {
  setups = [{ ...LOOP, check: null }];
  openStart();
  await settled();
  await click("tools", "my-loop");
  await withModel();
  answers["/api/run/preview"] = () => ({ ok: true, token: "t", setup: { name: "my-loop", check: setups[0].check } });
  answers["/api/preflight"] = () => ({ verdict: "go", checks: [] });
  answers["/api/run/start"] = () => ({ ok: true, run: "t/r::0" });
  answers["/api/setups/check"] = () => { setups = [{ ...LOOP, check: { ...READY, ready: false, lines: ["the skill `x` never reaches the model"] } }]; return { ok: true }; };
  await click("go");
  assert.match(text(), /Tools the skill `x` never reaches the model/);
  assert.deepEqual(sent("/api/run/start"), [], "what isn't ready doesn't start");

  // The folder is as it was. What was wrong may be put right outside it, like a key: it is checked again.
  answers["/api/setups/check"] = () => { setups = [LOOP]; return { ok: true }; };
  await click("close");
  openStart();
  await settled();
  await click("go");
  assert.match(text(), /Tools my-loop: everything arrives.*Start the run is going/);
  assert.equal(sent("/api/run/start")[0].tools, "my-loop");
  await click("close");
  openStart();
  await settled();
  await click("tools", "");
});

test("wrong input never reaches the checks: it is said beside the fields", async () => {
  await click("tab", "custom");
  await type("custom.base_url", "localhost");
  await type("custom.id", "m");
  answers["/api/run/preview"] = () => ({ ok: false, reason: "\"localhost\" is not an address." });
  await click("go");
  assert.match(screen(), /role="alert">&quot;localhost&quot; is not an address\./);
  assert.deepEqual(sent("/api/preflight"), []);
  assert.deepEqual(sent("/api/run/start"), []);
});

test("the custom API's new key is saved under its host's name before the start", async () => {
  await click("tab", "custom");
  await type("custom.base_url", "https://api.example.com/v1");
  await type("custom.id", "m");
  await type("custom.key", "+");
  await type("key", "sk-9");
  answers["/api/keys"] = ({ name }) => ({ ok: true, name });
  answers["/api/run/preview"] = () => ({ ok: false, reason: "stop here" });
  await click("go");
  assert.deepEqual(sent("/api/keys"), [{ name: "API_EXAMPLE_COM_API_KEY", key: "sk-9" }]);
  assert.equal(sent("/api/run/preview")[0].model.key, "API_EXAMPLE_COM_API_KEY");
});

test("the command says the same start in one line, quoted where a shell would trip", () => {
  assert.equal(commandFor({ model: { provider: "openrouter", id: "a/b-1.5" }, harness: "opencode", spend_limit: 20 }), "make run MODEL=openrouter/a/b-1.5 HARNESS=opencode LIMIT=20");
  assert.equal(
    commandFor({ model: { base_url: "http://localhost:11434/v1", id: "qwen3.6:35b", key: "K", context: 131072, price: { ...none, in: 0 } }, harness: "opencode", spend_limit: null }),
    "make run URL=http://localhost:11434/v1 MODEL=qwen3.6:35b KEY=K CONTEXT=131072 PRICE_IN=0 HARNESS=opencode",
  );
  assert.equal(commandFor({ model: { provider: "r", id: "~x;rm" }, harness: "opencode" }), "make run MODEL='r/~x;rm' HARNESS=opencode");
});

test("Escape closes the innermost thing first", async () => {
  await click("add", "provider");
  startEscape();
  assert.ok(isStartOpen());
  assert.doesNotMatch(screen(), /save-provider/);
  startEscape();
  assert.equal(isStartOpen(), false);
});

test("RUNS: one line per run, unknown is a dash, a click shows the whole fingerprint", () => {
  const run = {
    run: "t/openrouter/m/run-1::0", started_at: "2026-12-30T05:10:00Z", provider: "openrouter", model: "a/m", harness: "opencode@2.7.0", running: false,
    step: 14, steps: 14, passed: true, why_not: null, ending: null, cost_usd: 18.421, tokens: 28_500_000, turns: 1289, seconds: 3661, fingerprint: "abcdef0123456789",
  };
  const words = (results) => renderResults({ results }).replace(/[\s\S]*<div class="ledger-head">/, "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");
  assert.match(words([run]), /a\/m openrouter opencode 2\.7\.0 finished, 14 of 14 \$18\.42 28\.5M 1,289 1:01:01 abcdef01 $/);
  assert.match(words([{ ...run, passed: false, step: 12, ending: "out of context", cost_usd: null, tokens: null, fingerprint: null }]), /step 12 of 14 passed, out of context — — 1,289 1:01:01 — $/);
  assert.match(words([{ ...run, passed: false, step: null, why_not: "it was stopped" }]), /it was stopped/);
  assert.match(words([{ ...run, passed: false, running: true, step: 3 }]), /running, step 3 of 14 passed/);
  toggleResult(run.run);
  assert.match(words([run]), /abcdef0123456789 $/);
  toggleResult(run.run);
  assert.match(words([]), /No runs yet/);
  assert.match(words(null), /didn't answer/);
  assert.doesNotMatch(words([run]), /baseline|average|compar/i);
});
