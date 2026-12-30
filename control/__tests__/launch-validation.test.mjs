// Extracted verbatim from control/control.test.mjs — WO-LI18 split A.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

import { confirmationToken, restatement, refuse, DEFAULT_BENCH_PURPOSE } from "../contract.mjs";
import { finishValidate } from "../lib/validate.mjs";
import { RETIRED_ALIASES, readRoster } from "../roster.mjs";

import { HERE, BENCH } from "./_shared.mjs";

// The proxy in this repo's fixtures tags its bench aliases `opendyno-bench`, and the
// roster reads the purpose setting lazily per call — so the environment is set
// here, at module load, before any test builds a roster. (These fixtures are the
// REASON the neutral default is not asserted here: the setting is what makes a
// differently-tagged proxy usable at all.)
process.env.BENCH_PROXY_PURPOSE = "opendyno-bench";

// A resolved, unblocked BENCH_HELPERS=off setting — the shape the route hands
// finishValidate when the installation leaves helpers off (the default).
const OFF_HELPERS = {
  ok: true,
  off: true,
  value: null,
  source: "default",
  harness: { name: "opencode", version: "1.18.20" },
  blocked: false,
  refusals: [],
  warnings: [],
};

test("ROSTER: declared context comes from the proxy, never a local table", async () => {
  // The bench used to keep its own copy of each alias's window, and that copy
  // drifted. The proxy now reports context_length live from the runtime, and
  // the roster must show exactly that value.
  const proxy = {
    object: "list",
    data: [
      { id: "qwen3.6-35b-a3b-bench", upstream_model: "Qwen3.6-35B-A3B-MLX-8bit", purpose: "opendyno-bench", context_length: 262144, max_output_tokens: 32768 },
      { id: "deepseek-v4-flash-bench", upstream_model: "Vontra--DeepSeek-V4-Flash-0731-MXFP4-MLX", purpose: "opendyno-bench", context_length: 256512, max_output_tokens: 32768 },
      { id: "no-window", upstream_model: "x", purpose: "opendyno-bench" },
    ],
  };
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (url) =>
    new Response(JSON.stringify(String(url).includes("/v1/models") ? proxy : { data: [] }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  try {
    const roster = await readRoster({ proxyUrl: "http://x", runtimeUrl: "http://y" });
    const byId = Object.fromEntries(roster.models.map((m) => [m.id, m]));
    assert.equal(byId["qwen3.6-35b-a3b-bench"].declared_context, 262144);
    assert.equal(byId["deepseek-v4-flash-bench"].declared_context, 256512);
    assert.equal(byId["no-window"].declared_context, null, "an unreported window stays unknown, never guessed");
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("ROSTER: a retired alias is refused bench eligibility even when the proxy blesses it", async () => {
  // `okp-bench-worker` maps upstream to `auto` — a cell run on it measures
  // whichever model happened to be resident and records no identity. The design
  // is retired, but the PROXY still advertises the alias with purpose
  // 'opendyno-bench' (its roster lives in another service). Eligibility computed
  // from purpose alone therefore kept offering it a [+ baseline] button.
  const proxy = {
    object: "list",
    data: [
      { id: "okp-bench-worker", upstream_model: "auto", purpose: "opendyno-bench" },
      { id: "qwen3.6-35b-a3b-bench", upstream_model: "Qwen3.6-35B-A3B-MLX-8bit", purpose: "opendyno-bench" },
    ],
  };
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (url) =>
    new Response(JSON.stringify(String(url).includes("/v1/models") ? proxy : { data: [] }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  try {
    const roster = await readRoster({ proxyUrl: "http://x", runtimeUrl: "http://y" });
    const byId = Object.fromEntries(roster.models.map((m) => [m.id, m]));

    assert.equal(byId["okp-bench-worker"].bench_eligible, false, "a retired alias is never bench-eligible");
    assert.match(byId["okp-bench-worker"].retired_reason, /resident behind the proxy/);
    // It is still LISTED — vanishing without explanation looks like the proxy
    // lost it, which is a different and false diagnosis.
    assert.equal(byId["okp-bench-worker"].purpose, "opendyno-bench");
    assert.equal(byId["qwen3.6-35b-a3b-bench"].bench_eligible, true);
    assert.equal(byId["qwen3.6-35b-a3b-bench"].retired_reason, null);
    assert.deepEqual(roster.bench_models.map((m) => m.id), ["qwen3.6-35b-a3b-bench"]);
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("DRIFT: retired aliases match RETIRED_MODEL_ALIASES in config.py", () => {
  // The two sides cannot import each other (JS control plane, Python harness),
  // so they are pinned. A retirement declared on ONE side only is the dangerous
  // case: the CLI would refuse the alias while the board still offered it a
  // [+ baseline] button, or the reverse.
  const src = readFileSync(join(BENCH, "harness", "rosters.py"), "utf8");
  const block = /RETIRED_MODEL_ALIASES: dict\[str, str\] = \{([\s\S]*?)\n\}/.exec(src);
  assert.ok(block, "RETIRED_MODEL_ALIASES not found in config.py");
  const pythonIds = [...block[1].matchAll(/^\s{4}"([^"]+)":/gm)].map((m) => m[1]);
  assert.deepEqual(
    Object.keys(RETIRED_ALIASES).sort(),
    pythonIds.sort(),
    "a retirement is declared on one side only — the bench and the board disagree about what may run",
  );
});

test("DRIFT: bench purpose default matches model_catalog.py", () => {
  // One setting, one default, two languages. A machine with no BENCH_PROXY_PURPOSE
  // resolves bench aliases by the default, so if the bench and the board disagreed
  // about it they would disagree about WHICH MODELS MAY RUN — the board offering
  // cells the harness cannot resolve, or the reverse. Neither can import the other.
  const src = readFileSync(join(BENCH, "harness", "model_catalog.py"), "utf8");
  const pyDefault = /DEFAULT_BENCH_PURPOSE\s*=\s*"([^"]+)"/.exec(src);
  assert.ok(pyDefault, "DEFAULT_BENCH_PURPOSE not found in harness/model_catalog.py");
  assert.equal(
    DEFAULT_BENCH_PURPOSE,
    pyDefault[1],
    "the bench and the board disagree about the proxy purpose default",
  );
});

test("ROSTER: every retirement states its reason", () => {
  for (const id of Object.keys(RETIRED_ALIASES)) {
    assert.match(RETIRED_ALIASES[id], /retired/i, "a retirement states its reason");
  }
});

// ── CONFIRMATION: a stale token must not validate ────────────────────────────

test("confirmation token is a pure function of the parameters", () => {
  const a = confirmationToken({ model: "m", variant: "a", org: null });
  const b = confirmationToken({ model: "m", variant: "a", org: null });
  assert.equal(a, b);
});

test("changing ANY parameter invalidates the token", () => {
  const base = { model: "m", variant: "a", org: null };
  const t = confirmationToken(base);
  assert.notEqual(t, confirmationToken({ ...base, model: "other" }));
  assert.notEqual(t, confirmationToken({ ...base, variant: "b" }));
  assert.notEqual(t, confirmationToken({ ...base, org: "org-1" }));
  // The substrate is in the token: a local confirmation must never start a
  // billed cloud cell.
  assert.notEqual(t, confirmationToken({ ...base, kind: "cloud" }));
  // Compaction changes what the cell DOES — a compacted session runs on a
  // different turn/token scale than an uncompacted one. A token minted for one
  // resolved setting must never confirm another.
  assert.notEqual(t, confirmationToken({ ...base, compact: "70" }));
  // Helpers change what the cell DOES too — the token binds the resolved setting.
  assert.notEqual(t, confirmationToken({ ...base, helpers: "3" }));
});

test("NO CHAIN, NO SEED: a start payload has no chain/seed concept at all", async () => {
  // The standard method is ONE run: a baseline (build, then troubleshoot to
  // completion) or a variant B run of the same shape. There is no chaining from
  // a previous run's snapshot and no seeded start, so a chain/seed field in a
  // payload is neither a token part nor a parameter — it is IGNORED, and the
  // server has nothing to read it into.
  const base = { model: "m", variant: "a", org: null, kind: "local", compact: "off" };

  // 1. Neither a chain nor a seed can be bound into the token or the restatement.
  const chainish = { ...base, continuous: true, snapshotId: "snap-a" };
  assert.equal(confirmationToken(chainish), confirmationToken(base), "a chain/seed field must not reach the token");
  assert.equal(restatement(chainish), restatement(base), "…nor the words the operator confirms");
  assert.doesNotMatch(confirmationToken(base), /continuous|snapshotId/);
  assert.doesNotMatch(restatement(base), /continuous|snapshot|chain/i);

  // 2. A payload still carrying one is not refused and not honoured: the
  //    confirmation for the real parameters matches, so the start goes ahead
  //    exactly as previewed.
  const ok = await finishValidate(
    // compactSetting, not `compact`: the server resolves the setting, and it
    // decides the token.
    { ...base, compactSetting: { ok: true, off: true, pct: null }, helperSetting: OFF_HELPERS, entry: {}, cloud: null },
    { requireConfirm: true, runsRoot: null, payload: { ...chainish, confirm: confirmationToken(base) } },
  );
  assert.equal(ok.ok, true, "a stale chain/seed field must not block a run");
  assert.equal("continuous" in ok, false, "…and never comes back out of validation");
  assert.equal("snapshotId" in ok, false);

  // 3. The routes never launch with a seed and never read a chain field: one
  //    path from build to completion, no branch on how the worktree is primed.
  const routesDir = join(HERE, "routes");
  const routeFiles = readdirSync(routesDir).filter((f) => f.endsWith(".mjs"));
  assert.ok(routeFiles.length > 0, "no route files found — this check would pass vacuously");
  for (const file of routeFiles) {
    const src = readFileSync(join(routesDir, file), "utf8");
    for (const needle of ['--seed-snapshot', "/api/continuous", "payload.continuous", "payload.snapshotId"]) {
      assert.ok(!src.includes(needle), `routes/${file} still carries ${needle}`);
    }
  }
});

test("COMPACTION: the token binds the resolved setting, and the restatement names it", () => {
  const base = { model: "m", variant: "a", org: null, kind: "local" };
  const off = confirmationToken({ ...base, compact: "off" });
  const above = confirmationToken({ ...base, compact: "70" });
  assert.notEqual(off, above, "each resolved setting is its own token");
  assert.match(off, /compact=off/);
  assert.match(above, /compact=70/);
  // STATED PLAINLY. An operator who sees nothing cannot tell which compaction
  // setting the cell will run.
  assert.match(restatement({ ...base, compact: "off" }), /compaction: OFF/);
  assert.match(restatement({ ...base, compact: "70" }), /compaction: ABOVE 70%/);
  // A refused-by-omission setting never reaches the words: the default is OFF.
  assert.match(restatement(base), /compaction: OFF/);
  assert.match(confirmationToken(base), /compact=off/);
});

test("HELPERS: the token binds the resolved setting, and the restatement names it", () => {
  const base = { model: "m", variant: "a", org: null, kind: "local" };
  const off = confirmationToken({ ...base, helpers: "off" });
  const on = confirmationToken({ ...base, helpers: "3" });
  assert.notEqual(off, on, "each resolved setting is its own token");
  assert.match(off, /helpers=off/);
  assert.match(on, /helpers=3/);
  // STATED PLAINLY. An operator who sees nothing cannot tell which helpers
  // setting the cell will run.
  assert.match(restatement({ ...base, helpers: "off" }), /helpers: OFF/);
  assert.match(restatement({ ...base, helpers: "3" }), /helpers: up to 3 at once/);
  // A refused-by-omission setting never reaches the words: the default is OFF.
  assert.match(restatement(base), /helpers: OFF/);
  assert.match(confirmationToken(base), /helpers=off/);
});

test("HELPERS: a setting that did not resolve is refused BY NAME, with the resolver's reason", async () => {
  const src = readFileSync(join(BENCH, "control", "lib", "validate.mjs"), "utf8");
  assert.match(src, /refuse\(\s*"bad_helper_setting"/);

  const reason = "BENCH_HELPERS=nine is not allowed — 'off' or a whole number 1–8";
  const refused = await finishValidate(
    {
      model: "m",
      variant: "a",
      kind: "local",
      entry: {},
      cloud: null,
      compactSetting: { ok: true, off: true, pct: null },
      helperSetting: { ok: false, reason },
      challengeId: "",
    },
    { requireConfirm: false, runsRoot: null, payload: {} },
  );
  assert.equal(refused.ok, false);
  assert.equal(refused.code, "bad_helper_setting");
  assert.equal(refused.reason, reason, "the resolver's own reason names the bad value");
});

test("HELPERS: a missing harness capability is refused by name, naming the item and message", async () => {
  const blockedSetting = {
    ok: true,
    off: false,
    value: 3,
    source: ".env",
    harness: { name: "opencode", version: "1.18.20" },
    blocked: true,
    refusals: [{ item: "helpers", message: "this harness has no helpers — set BENCH_HELPERS=off to run it" }],
    warnings: [],
  };
  const refusal = await finishValidate(
    {
      model: "m",
      variant: "a",
      kind: "local",
      entry: {},
      cloud: null,
      compactSetting: { ok: true, off: true, pct: null },
      helperSetting: blockedSetting,
      challengeId: "",
    },
    { requireConfirm: false, runsRoot: null, payload: {} },
  );
  assert.equal(refusal.ok, false);
  assert.equal(refusal.code, "harness_capability_missing");
  assert.match(refusal.reason, /helpers/);
  assert.match(refusal.reason, /this harness has no helpers/);

  // Preview opts out so the confirm frame can show the refusal as a dead line.
  const previewed = await finishValidate(
    {
      model: "m",
      variant: "a",
      kind: "local",
      entry: {},
      cloud: null,
      compactSetting: { ok: true, off: true, pct: null },
      helperSetting: blockedSetting,
      challengeId: "",
    },
    { requireConfirm: false, runsRoot: null, payload: {}, allowBlockedCapability: true },
  );
  assert.equal(previewed.ok, true);
  assert.equal(previewed.helpers, "3", "the resolved setting still binds the token");
});

test("COMPACTION: a setting that did not resolve is refused BY NAME, with the resolver's reason", async () => {
  // The setting comes from BENCH_COMPACT_ABOVE through scripts/bench_compact_setting.py.
  // A bad value is refused rather than coerced to something the operator never saw.
  const src = readFileSync(join(BENCH, "control", "lib", "validate.mjs"), "utf8");
  assert.match(src, /refuse\(\s*"bad_compact_setting"/);

  const reason = 'BENCH_COMPACT_ABOVE="sometimes" is not a percentage or off';
  const refused = await finishValidate(
    {
      model: "m",
      variant: "a",
      kind: "local",
      entry: {},
      cloud: null,
      compactSetting: { ok: false, reason },
      helperSetting: OFF_HELPERS,
      challengeId: "",
    },
    { requireConfirm: false, runsRoot: null, payload: {} },
  );
  assert.equal(refused.ok, false);
  assert.equal(refused.code, "bad_compact_setting");
  assert.equal(refused.reason, reason, "the resolver's own reason names the bad value");
});

test("COMPACTION: a missing harness capability is refused by name, naming the item and message", async () => {
  const src = readFileSync(join(BENCH, "control", "lib", "validate.mjs"), "utf8");
  assert.match(src, /if \(compactSetting\.blocked === true/);
  assert.match(src, /refuse\(\s*"harness_capability_missing"/);

  const blockedSetting = {
    ok: true,
    off: false,
    pct: 88,
    harness: { name: "opencode", version: "1.18.20" },
    blocked: true,
    refusals: [{ item: "self_compacts_at", message: "the compaction line is too high" }],
    warnings: [],
  };
  const refusal = await finishValidate(
    {
      model: "m",
      variant: "a",
      kind: "local",
      entry: {},
      cloud: null,
      compactSetting: blockedSetting,
      helperSetting: OFF_HELPERS,
      challengeId: "",
    },
    { requireConfirm: false, runsRoot: null, payload: {} },
  );
  assert.equal(refusal.ok, false);
  assert.equal(refusal.code, "harness_capability_missing");
  assert.match(refusal.reason, /self_compacts_at/);
  assert.match(refusal.reason, /the compaction line is too high/);

  // Preview opts out so the confirm frame can show the refusal as a dead line.
  const previewed = await finishValidate(
    {
      model: "m",
      variant: "a",
      kind: "local",
      entry: {},
      cloud: null,
      compactSetting: blockedSetting,
      helperSetting: OFF_HELPERS,
      challengeId: "",
    },
    { requireConfirm: false, runsRoot: null, payload: {}, allowBlockedCapability: true },
  );
  assert.equal(previewed.ok, true);
  assert.equal("blocked" in previewed, false);
});

test("COMPACTION: preview surfaces the harness statement and verdict; start refuses a blocked setting", () => {
  const preview = previewHandlerSource();
  for (const field of ["harness", "blocked", "refusals", "warnings"]) {
    assert.match(
      preview,
      new RegExp(`${field}:\\s*compactSetting\\.${field}`),
      `preview must return compactSetting.${field}`,
    );
  }
  assert.match(
    preview,
    /allowBlockedCapability:\s*true/,
    "preview must not refuse a blocked setting — the confirm frame shows it as a dead line",
  );

  const startIdx = RUN_ROUTES_SRC.indexOf('path: "/api/run/start"');
  assert.notEqual(startIdx, -1, "the /api/run/start route disappeared");
  const start = RUN_ROUTES_SRC.slice(startIdx);
  assert.match(start, /if \(compactSetting\.blocked === true\)/);
  assert.match(start, /sendJson\(res, 400, refuse\(\s*"harness_capability_missing"/);

  const resolver = RUN_ROUTES_SRC.slice(
    RUN_ROUTES_SRC.indexOf("export async function resolveCompactSetting"),
    RUN_ROUTES_SRC.indexOf("export const routes"),
  );
  for (const field of ["harness", "blocked", "refusals", "warnings"]) {
    assert.match(resolver, new RegExp(`${field}:`), `resolveCompactSetting must expose ${field}`);
  }
});

test("HELPERS: preview surfaces the resolved setting and verdict; start refuses a blocked setting", () => {
  const preview = previewHandlerSource();
  assert.match(preview, /resolveHelpersSetting\(payload\)/, "preview must resolve BENCH_HELPERS");
  assert.match(preview, /helperSetting,/, "preview must pass the resolved setting to validation");
  for (const field of ["off", "value", "source", "blocked", "refusals", "warnings"]) {
    assert.match(
      preview,
      new RegExp(`${field}:\\s*helperSetting\\.${field}`),
      `preview must return helperSetting.${field}`,
    );
  }

  const startIdx = RUN_ROUTES_SRC.indexOf('path: "/api/run/start"');
  const start = RUN_ROUTES_SRC.slice(startIdx);
  assert.match(start, /resolveHelpersSetting\(payload\)/, "start must resolve BENCH_HELPERS");
  assert.match(start, /if \(helperSetting\.blocked === true\)/);
  assert.match(start, /sendJson\(res, 400, refuse\(\s*"harness_capability_missing"/);

  const resolver = RUN_ROUTES_SRC.slice(
    RUN_ROUTES_SRC.indexOf("export async function resolveHelpersSetting"),
    RUN_ROUTES_SRC.indexOf("export const routes"),
  );
  for (const field of ["harness", "blocked", "refusals", "warnings"]) {
    assert.match(resolver, new RegExp(`${field}:`), `resolveHelpersSetting must expose ${field}`);
  }
  assert.match(resolver, /bench_helpers_setting\.py/, "the helpers resolver is its one Python entry point");
});

test("COMPACTION: the confirm frame renders the capability refusal and warnings from the preview", () => {
  const src = readFileSync(join(BENCH, "dashboard", "panels", "create.js"), "utf8");
  assert.match(src, /function capabilityLines\(/);
  assert.match(src, /kind:\s*"dead"/);
  assert.match(src, /glyph:\s*"✕"/);
  assert.match(src, /glyph:\s*"⚠"/);
  assert.match(src, /data\.blocked === true/);
  assert.match(src, /\$\{capabilityLines\(\)\}/);
  for (const field of ["harness", "blocked", "refusals", "warnings"]) {
    assert.match(src, new RegExp(`ui\\.${field}\\s*=`), `the preview fields must be stored on ui.${field}`);
  }
});

test("COMPACTION: a stale compact request field is refused as compact_field_removed", () => {
  const src = readFileSync(join(BENCH, "control", "routes", "run.mjs"), "utf8");
  assert.match(src, /if \(payload && typeof payload === "object" && "compact" in payload\)/);
  assert.match(src, /refuse\(\s*"compact_field_removed"/);
  assert.match(src, /compaction is now the BENCH_COMPACT_ABOVE/);
});

test("REQUIRE TODOS: every name that reads the value is in a scope that HAS it", () => {
  // THE BUG THIS EXISTS FOR. `requireTodos` was added to validateStart's
  // PARAMETERS and to the launch argv, but never to what validateStart RETURNS
  // — so the launch site destructured a field that was not there, and the
  // /api/preflight handler referenced a name that did not exist in its scope at
  // all. `node --check` passed (the syntax is fine) and the whole 234-test
  // suite passed, because nothing here executed those two lines. The board got
  // HTTP 500 "requireTodos is not defined" on the first click.
  //
  // Source-shape assertions are the cheap guard for a plain-JS server with no
  // type checker: they cost nothing and they pin the three points that have to
  // agree.
  // The launch route moved from server.mjs to routes/run.mjs (LI-14 phase 2).
  const src = readFileSync(join(BENCH, "control", "routes", "run.mjs"), "utf8");
  // The success return lives in finishValidate, which moved to lib/validate.mjs
  // (LI-14 phase 1); the destructures and the argv push below are route code
  // and live in routes/run.mjs.
  const validateSrc = readFileSync(join(BENCH, "control", "lib", "validate.mjs"), "utf8");

  // 1. validateStart must RETURN it, or every consumer destructures undefined.
  // Assert the FIELD is in the return, not the exact field list — pinning the
  // whole list makes every later addition look like a regression.
  const ret = validateSrc.match(/return \{ ok: true,[^}]*\}/);
  assert.ok(ret, "validateStart's success return not found");
  assert.match(ret[0], /requireTodos/, "validateStart must return requireTodos, not merely accept it");

  // 2. Every site that destructures the launch parameters off `check` must
  //    take it too — those are the same object, and a partial destructure is a
  //    silent undefined.
  const destructures = src.match(/const \{ model, variant, kind, cloud[^}]*\} = check;/g) ?? [];
  assert.ok(destructures.length >= 2, "expected the preview and launch destructures");
  for (const d of destructures) {
    assert.match(d, /requireTodos/, `destructure missing requireTodos: ${d}`);
  }

  // 3. The flag reaches the harness.
  assert.match(src, /if \(requireTodos\) argv\.push\("--require-todos"\)/);
});

test("REQUIRE TODOS: the value is on the LAUNCH payload, not a bystander function", () => {
  // THE BUG THIS EXISTS FOR. `requireTodos` was added to `createSelection()`,
  // which reads like the launch payload and is not: the real body is built
  // inline in the launch flow and spread into both /api/run/preview and
  // /api/run/start. The toggle rendered, persisted, and posted nothing. The
  // cell came up with REQUIRE_TODOS empty and the agent worked without todos.
  //
  // Pin it to the object that is actually sent, right beside the compact line
  // it must live next to.
  const src = readFileSync(join(BENCH, "dashboard", "panels", "create.js"), "utf8");

  const launch = src.slice(src.indexOf("const payload = { model: ui.model"));
  const body = launch.slice(0, launch.indexOf("/api/run/start"));
  assert.match(
    body,
    /payload\.requireTodos = requireTodosOn\(\)/,
    "the launch payload must carry the operator's switch, or the flag never leaves the browser",
  );

  // And it must be read from the drawer's store, never mirrored into `ui` —
  // a second copy would drift the moment the operator flips it mid-wizard.
  // The symbol must come from the drawer's store; the import line may carry
  // other symbols beside it.
  const imp = src.match(/import \{[^}]*\} from "\.\/switches\.js"/);
  assert.ok(imp, "create.js must import from switches.js");
  assert.match(imp[0], /requireTodosOn/, "never mirror the preference into `ui` — read it from the store");
});

test("REQUIRE TODOS: the preflight handler does NOT pass a flag preflight cannot take", () => {
  // /api/preflight shells out to bench_preflight.py, which has no
  // --require-todos argument — and its `compact` is a URL search param, not the
  // validated launch value. An insertion there was both a scope error and a bad
  // flag. Pin the shape so it cannot come back.
  // The preflight route moved from server.mjs to routes/run.mjs (LI-14 phase
  // 2); the entry's `path:` literal is the route's pin there.
  const src = readFileSync(join(BENCH, "control", "routes", "run.mjs"), "utf8");
  const handler = src.slice(src.indexOf('path: "/api/preflight"'));
  const body = handler.slice(0, handler.indexOf("execFile("));
  assert.ok(
    !body.includes("--require-todos"),
    "the preflight argv must not carry a flag bench_preflight.py does not define",
  );
});

test("PAUSE AFTER GRADE: the pause is derived from dev mode, bound into the token, and has no operator flag", async () => {
  // The pause after each grade is a capability of the SERVER's dev mode
  // (devmode.mjs), not a request field: an unattended measurement is never
  // paused by a payload, and a dev-mode run never needs one. What the token
  // binds is the mode, so a preview shown in one mode cannot start a run in
  // the other.
  const p = { model: "m", variant: "a", org: null, kind: "local", compact: "off" };
  assert.equal(
    confirmationToken(p),
    confirmationToken({ ...p, devPause: false }),
    "dev mode off leaves the token as it was",
  );
  assert.notEqual(confirmationToken({ ...p, devPause: true }), confirmationToken(p));
  assert.match(confirmationToken({ ...p, devPause: true }), /dev_pause=on/);
  assert.match(restatement({ ...p, devPause: true }), /dev mode is ON/);
  assert.doesNotMatch(restatement(p), /pause/i, "no pause line while dev mode is off");

  // The route reads the mode itself; validation refuses nothing for it, because
  // there is no operator flag left to accept or refuse.
  const src = readFileSync(join(BENCH, "control", "routes", "run.mjs"), "utf8");
  assert.match(src, /resolveDevMode\(\{ benchRoot: BENCH_ROOT \}\)/, "the route reads the server's dev mode");
  assert.match(src, /if \(devPause\) argv\.push\("--pause-after-grade"\)/, "the one pause flag reaches the harness");
  assert.doesNotMatch(src, /payload\.pauseAfterGrade/, "no pause flag is accepted off the wire");

  const validate = readFileSync(join(BENCH, "control", "lib", "validate.mjs"), "utf8");
  assert.doesNotMatch(validate, /dev_mode_off/, "nothing is refused: the flag it gated is gone");
  assert.doesNotMatch(validate, /payload\?\.pauseAfterGrade/, "validation reads no pause from the payload");

  // Dev mode off is not an obstacle to any start, and the old flag is not part
  // of the validated shape anymore.
  const off = await finishValidate(
    {
      model: "m-a", variant: "a", org: null, kind: "local", entry: {}, cloud: null, challengeId: "",
      compactSetting: { ok: true, off: true, pct: null },
      helperSetting: OFF_HELPERS,
    },
    { requireConfirm: false, runsRoot: null, payload: {}, devPause: false },
  );
  assert.equal(off.ok, true);
  assert.equal("pauseAfterGrade" in off, false, "the per-run flag is not part of the shape");
});

test("every refusal carries a human-readable reason", () => {
  const r = refuse("run_in_flight", "a cell is running");
  assert.equal(r.ok, false);
  assert.equal(r.code, "run_in_flight");
  assert.ok(r.reason.length > 0);
});

// ── GUARD: preview must validate the same parameters start does ──────────────
//
// REAL DEFECT, 2026-08-12. /api/run/preview minted a confirmation token for ANY
// payload without validating it. An ON cell with no org returned 200, so the UI
// armed a confirm button for a run that /api/run/start would then refuse with
// `org_required` — the refusal arrived AFTER the operator committed, which is
// the one place it is useless.
//
// server.mjs calls listen() at import, so it cannot be imported into a test
// process — and since LI-14 phase 2 the preview/start route bodies live in
// control/routes/run.mjs, so these assertions read THAT source instead. That
// is weaker than calling the function, and it is chosen deliberately: a source
// assertion that pins the two load-bearing details is worth more than no guard
// at all on a bug that already shipped once.
const RUN_ROUTES_SRC = readFileSync(join(HERE, "routes", "run.mjs"), "utf8");

function previewHandlerSource() {
  const start = RUN_ROUTES_SRC.indexOf('path: "/api/run/preview"');
  assert.notEqual(start, -1, "the /api/run/preview route disappeared");
  const end = RUN_ROUTES_SRC.indexOf('path: "/api/run/start"', start);
  assert.notEqual(end, -1, "could not find the end of the preview handler");
  return RUN_ROUTES_SRC.slice(start, end);
}

test("preview validates parameters through the same path as start", () => {
  const src = previewHandlerSource();
  assert.match(
    src,
    /validateStart\(/,
    "preview no longer calls validateStart — it can once again mint a token for a run start would refuse",
  );
});

test("preview does not demand the token it exists to mint", () => {
  const src = previewHandlerSource();
  assert.match(
    src,
    /requireConfirm:\s*false/,
    "preview must pass requireConfirm:false — requiring the confirmation there is " +
      "circular and refuses every valid preview with bad_confirmation",
  );
});

test("preview reports the serial gate without refusing on it", () => {
  const src = previewHandlerSource();
  // can_start is a fact about NOW, not about the parameters. Reviewing the next
  // cell while one is in flight must stay possible, so preview overrides the
  // gate for validation and surfaces it as a separate advisory field.
  assert.match(src, /can_start:\s*true/, "preview must not refuse on the serial gate");
  assert.match(src, /blocked_now/, "preview must still surface that a run is in flight");
});

test("start still requires the confirmation token", () => {
  const startIdx = RUN_ROUTES_SRC.indexOf('path: "/api/run/start"');
  assert.notEqual(startIdx, -1, "the /api/run/start route disappeared");
  const src = RUN_ROUTES_SRC.slice(startIdx, startIdx + 1600);
  assert.doesNotMatch(
    src,
    /requireConfirm:\s*false/,
    "start must NEVER skip confirmation — that is what makes the second click meaningful",
  );
});

test("the board never mints its own confirmation token", () => {
  // A client-generated confirmation confirms nothing the server can trust. The
  // token fingerprints the exact parameters, so it must be RECEIVED from
  // /api/run/preview and echoed back verbatim — never reconstructed in the
  // browser, which would let a stale confirmation start a run with parameters
  // the operator never saw. Run-START lives in create.js's launchCell (one
  // uninterrupted preview→start sequence); runstart.js is now the STOP surface.
  const src = readFileSync(join(BENCH, "dashboard", "panels", "create.js"), "utf8");
  assert.match(src, /pvData\.token/, "create.js must read the token from the preview response");
  assert.match(
    src,
    /confirm:\s*pvData\.token/,
    "create.js must echo the preview token verbatim to /api/run/start",
  );
  assert.ok(
    !/confirmationToken/.test(src),
    "create.js references confirmationToken — the browser must never compose one",
  );
});

test("changing a run parameter disarms a pending confirmation", () => {
  // The token is a fingerprint of the parameters; a stale one must never
  // survive an edit. The old two-step flow (preview, then a separate START
  // click) needed an explicit disarm() on every parameter change. The
  // one-click launchCell flow replaced it: preview→start is one uninterrupted
  // sequence and the token lives in a function-local (pvData), so there is no
  // pending confirmation to disarm — the property holds by construction.
  const src = readFileSync(join(BENCH, "dashboard", "panels", "create.js"), "utf8");
  assert.match(
    src,
    /const\s+pvData\s*=\s*await\s+pv\.json/,
    "the preview token must be function-local — it cannot outlive the launch and go stale",
  );
});

test("the dashboard server stays read-only: no write route, no POST handler", () => {
  // GET-only, bench repo mounted :ro, uid 1000, no docker socket. Those are
  // kernel-enforced properties and they are what make "the dashboard corrupted
  // a run" impossible rather than merely unlikely. Every write goes to the
  // control plane, which the browser posts to directly.
  const src = readFileSync(join(BENCH, "dashboard", "server.mjs"), "utf8");
  assert.ok(
    !/req\.method\s*===\s*"POST"/.test(src),
    "the dashboard server handles a POST — writes belong to the control plane alone",
  );
});

// ─────────────────────────────────────────────────────────────────────────────
// GATE WALL (WO-GATE-ROSTER)
//
// The wall answers a question `failed_gates` structurally could not: for every
// gate in the suite, what happened to it? These tests pin the distinctions that
// make that answer honest — most importantly that "no result" is never allowed
// to read as "passed".
// ─────────────────────────────────────────────────────────────────────────────

/** A minimal two-phase roster; enough to exercise every fold branch. */

