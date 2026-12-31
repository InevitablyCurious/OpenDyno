// THE START SCREEN — one screen for one run: which model, which harness, how many helpers,
// which tools, and maybe a spend limit. Everything it knows comes from the control plane
// (/api/providers, /api/models), and the same start works from a terminal:
// "Copy as command" writes it down (docs/run.md).
//
// Typed keys live here until they are saved and are never read back.

import { esc } from "../board.js";
import { graderWorkerTarget } from "./switches.js";
import { refreshChallenges, readyChallenges } from "./challenge.js";
import { launchRun, launchBody, launchDone } from "./launch.js";

const NUMBERS = [
  ["context", "Context", "tokens"],
  ["in", "In", "$"],
  ["out", "Out", "$"],
  ["cache_read", "Cache read", "$"],
  ["cache_write", "Cache write", "$"],
];
/** The ones that are coming; what can be chosen today is what /api/providers names. */
const COMING = ["Hermes"];
/** How many helpers may work at once. */
const HELPERS = [["off", "None"], ...["1", "2", "3", "4", "5", "6", "7", "8"].map((n) => [n, n]), ["unlimited", "Unlimited"]];
/** The model list under the search field never grows past this many rows. */
const SHOWN = 60;

const noNumbers = () => Object.fromEntries(NUMBERS.map(([k]) => [k, ""]));

const ui = {
  open: false,
  tab: "list",
  // ── Provider List ──
  providers: null,
  keyNames: [],
  harnesses: [],
  harness: null,
  // ── Tools ── the folders in setups/, and the one the run works with (null: none).
  setups: [],
  tools: null,
  // null: not chosen here, so the run gets the usual ones.
  helpers: null,
  usualHelpers: "off",
  provider: null,
  lists: {},
  model: null,
  picking: false,
  query: "",
  // Sizes for a listed model whose provider doesn't state them.
  sizes: noNumbers(),
  // ── "+" ── "provider", "model" or null, and what is typed into it.
  adding: null,
  draft: {},
  // ── Custom API ──
  custom: { base_url: "", id: "", key: "", ...noNumbers() },
  // A key that is typed in but not saved yet, and whether its field is open.
  key: "",
  keyOpen: false,
  limit: "",
  challenge: null,
  busy: false,
  error: null,
  command: null,
};

let repaint = () => {};
/** board.js hands in its render, so an answer that arrives later is painted. */
export function onStartChange(fn) {
  repaint = fn;
}

export const isStartOpen = () => ui.open;

export function openStart() {
  Object.assign(ui, { open: true, picking: false, adding: null, key: "", keyOpen: false, busy: false, error: null, command: null });
  launchDone();
  refreshChallenges();
  void loadProviders();
  void loadSetups();
}

export function closeStart() {
  ui.open = false;
  ui.key = "";
  launchDone();
}

// ── talking to the control plane ────────────────────────────────────────────

async function ask(path, body) {
  try {
    const res = await fetch(path, body === undefined ? undefined : {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    });
    return (await res.json().catch(() => null)) ?? { ok: false, reason: `the control plane gave no readable answer (HTTP ${res.status})` };
  } catch (err) {
    return { ok: false, reason: `the control plane can't be reached: ${err?.message ?? err}` };
  }
}

async function loadProviders() {
  const out = await ask("/api/providers");
  if (out.ok) {
    ui.providers = out.providers;
    ui.keyNames = out.key_names;
    ui.harnesses = out.harnesses;
    ui.usualHelpers = out.helpers;
    // The first one that could start right away, else the first.
    if (!provider()) ui.provider = (ui.providers.find((p) => !p.key || p.key_source) ?? ui.providers[0])?.id ?? null;
    void loadModels();
  } else {
    ui.error = out.reason;
  }
  repaint();
}

/** The setups, and again while one of them is being checked. */
async function loadSetups() {
  const out = await ask("/api/setups");
  if (out.ok) ui.setups = out.setups ?? [];
  if (!setup()) ui.tools = null;
  repaint();
  if (ui.open && ui.setups.some((s) => s.checking)) setTimeout(loadSetups, 1000);
}

async function loadModels({ again = false } = {}) {
  const id = ui.provider;
  if (!id || (ui.lists[id]?.models && !again)) return;
  ui.lists[id] = { ...ui.lists[id], loading: true };
  const out = await ask(`/api/models?provider=${encodeURIComponent(id)}`);
  ui.lists[id] = { loading: false, models: out.models ?? [], error: out.ok ? out.error : out.reason };
  repaint();
}

// ── what is chosen ──────────────────────────────────────────────────────────

const provider = () => ui.providers?.find((p) => p.id === ui.provider) ?? null;
const list = () => ui.lists[ui.provider] ?? { loading: true, models: [] };
const model = () => list().models?.find((m) => m.id === ui.model) ?? null;
const custom = () => ui.tab === "custom";
const setup = () => ui.setups.find((s) => s.name === ui.tools) ?? null;
/** The chosen harness; the server's default is the first one it lists (opencode today). */
const harness = () => ui.harness ?? ui.harnesses[0]?.id ?? "opencode";
/** How many helpers a run gets that doesn't choose: a setup with helpers brings its own number. */
const usual = () => setup()?.usual_helpers ?? ui.usualHelpers;

/** The name a typed key gets in .env: "LM Studio" → LM_STUDIO_API_KEY. */
const keyNameFor = (name) => `${String(name).toUpperCase().replace(/[^A-Z0-9]+/g, "_").replace(/^_+|_+$/g, "") || "MODEL"}_API_KEY`;
const hostOf = (address) => { try { return new URL(address).hostname; } catch { return ""; } };

const numbersOf = (from) => ({
  context: from.context === "" ? null : Number(from.context),
  price: Object.fromEntries(["in", "out", "cache_read", "cache_write"].map((k) => [k, from[k] === "" ? null : Number(from[k])])),
});

/** What the run is asked for, exactly as a terminal would send it. */
function request() {
  return {
    model: custom()
      ? { base_url: ui.custom.base_url.trim(), id: ui.custom.id.trim(), key: customKey(), ...numbersOf(ui.custom) }
      : { provider: ui.provider, id: ui.model ?? "" },
    harness: harness(),
    ...(ui.helpers === null ? {} : { helpers: ui.helpers }),
    ...(ui.tools === null ? {} : { tools: ui.tools }),
    spend_limit: ui.limit === "" ? null : Number(ui.limit),
    ...(ui.challenge ? { challenge: ui.challenge } : {}),
  };
}

const NEW_KEY = "+";
const customKey = () => (ui.custom.key === NEW_KEY ? keyNameFor(hostOf(ui.custom.base_url)) : ui.custom.key || null);

/** Is there a model to start with? */
const chosen = () => (custom() ? Boolean(ui.custom.base_url && ui.custom.id) : Boolean(ui.model));

/** Can a spend limit work? Only with a price for in and out. */
function priced() {
  const from = custom() || !model()?.context ? (custom() ? ui.custom : ui.sizes) : model().price;
  return [from?.in, from?.out].every((v) => v !== null && v !== undefined && v !== "");
}

/** The same start as one line for a terminal. */
export function commandFor({ model: m, harness, helpers, tools, spend_limit, challenge }) {
  const quote = (v) => (/^[\w@%+:,./-]+$/.test(String(v)) ? String(v) : `'${String(v).replaceAll("'", `'\\''`)}'`);
  const parts = m.base_url !== undefined
    ? [["URL", m.base_url], ["MODEL", m.id], ["KEY", m.key], ["CONTEXT", m.context], ["PRICE_IN", m.price.in], ["PRICE_OUT", m.price.out], ["PRICE_CACHE_READ", m.price.cache_read], ["PRICE_CACHE_WRITE", m.price.cache_write]]
    : [["MODEL", `${m.provider}/${m.id}`]];
  parts.push(["HARNESS", harness], ["HELPERS", helpers], ["TOOLS", tools], ["LIMIT", spend_limit], ["CHALLENGE", challenge]);
  return ["make run", ...parts.filter(([, v]) => v !== null && v !== undefined && v !== "").map(([k, v]) => `${k}=${quote(v)}`)].join(" ");
}

// ── acting ──────────────────────────────────────────────────────────────────

/** What is typed into a key field goes to .env under this name. */
async function saveKey(name) {
  const out = await ask("/api/keys", { name, key: ui.key });
  if (!out.ok) return out;
  ui.key = "";
  ui.keyOpen = false;
  ui.lists = {};
  return out;
}

const ACTS = {
  tab: (t) => { ui.tab = t.dataset.value; ui.error = null; ui.command = null; ui.key = ""; ui.adding = null; },
  pick: () => { ui.picking = !ui.picking; ui.query = ""; },
  model: (t) => { ui.model = t.dataset.value; ui.picking = false; ui.query = ""; ui.sizes = noNumbers(); ui.command = null; ui.error = null; },
  add: (t) => { ui.adding = ui.adding === t.dataset.value ? null : t.dataset.value; ui.draft = {}; ui.key = ""; ui.error = null; ui.picking = false; },
  "key-open": () => { ui.keyOpen = !ui.keyOpen; ui.key = ""; },
  challenge: (t) => { ui.challenge = t.dataset.value; },
  helpers: (t) => { ui.helpers = t.dataset.value; ui.command = null; },
  harness: (t) => {
    ui.harness = t.dataset.value;
    if (setup() && setup().harness && setup().harness !== harness()) ui.tools = null;
    ui.command = null;
  },
  tools: (t) => { ui.tools = t.dataset.value || null; ui.command = null; },
  async check() {
    const out = await ask("/api/setups/check", { name: ui.tools });
    if (!out.ok) return void (ui.error = out.reason);
    await loadSetups();
  },
  close: () => closeStart(),
  async "save-key"() {
    const out = await saveKey(provider().key ?? keyNameFor(provider().name));
    if (!out.ok) return void (ui.error = out.reason);
    await loadProviders();
  },
  async "save-provider"() {
    const { name = "", base_url = "" } = ui.draft;
    const key = ui.key ? keyNameFor(name) : null;
    const out = await ask("/api/providers", { name, base_url, key });
    if (!out.ok) return void (ui.error = out.reason);
    if (key) {
      const saved = await saveKey(key);
      if (!saved.ok) return void (ui.error = saved.reason);
    }
    Object.assign(ui, { adding: null, provider: out.provider, model: null, sizes: noNumbers() });
    await loadProviders();
  },
  async "save-model"() {
    const out = await ask("/api/models", { provider: ui.provider, id: ui.draft.id, ...numbersOf({ ...noNumbers(), ...ui.draft }) });
    if (!out.ok) return void (ui.error = out.reason);
    Object.assign(ui, { adding: null, model: out.model });
    await loadModels({ again: true });
  },
  async remove(t) {
    const out = await ask("/api/providers/remove", { provider: ui.provider, ...(t.dataset.value ? { model: t.dataset.value } : {}) });
    if (!out.ok) return void (ui.error = out.reason);
    if (t.dataset.value) { ui.model = null; await loadModels({ again: true }); } else { ui.provider = null; ui.model = null; await loadProviders(); }
  },
  async command() {
    ui.command = commandFor(request());
    try { await navigator.clipboard.writeText(ui.command); ui.copied = true; } catch { ui.copied = false; }
  },
  async go() {
    // A key and a size that were typed in belong to the list from now on.
    if (custom() && ui.custom.key === NEW_KEY && ui.key) {
      const out = await saveKey(customKey());
      if (!out.ok) return void (ui.error = out.reason);
      ui.custom.key = out.name;
      ui.keyNames = [...new Set([...ui.keyNames, out.name])];
    }
    if (!custom() && model() && !model().context) {
      const out = await ask("/api/models", { provider: ui.provider, id: ui.model, ...numbersOf(ui.sizes) });
      if (!out.ok) return void (ui.error = out.reason);
      await loadModels({ again: true });
    }
    const wanted = request();
    // Wrong input is said here, beside the fields; only a start that could go shows the list.
    const seen = await ask("/api/run/preview", wanted);
    if (!seen.ok) return void (ui.error = seen.reason);
    await launchRun({ ...wanted, graderWorkerTarget: graderWorkerTarget() }, repaint, seen.setup);
  },
};

/** A click on something with `data-start`. */
export async function startAct(t) {
  if (ui.busy) return;
  const act = ACTS[t.dataset.start];
  if (!act) return;
  ui.error = null;
  const waiting = act(t);
  if (!(waiting instanceof Promise)) {
    repaint();
    // The search field takes the place of the button that was pressed.
    if (ui.picking) globalThis.document?.querySelector('[data-start-field="query"]')?.focus();
    return;
  }
  ui.busy = t.dataset.start;
  repaint();
  await waiting;
  ui.busy = false;
  repaint();
}

/** A click beside the open model list closes it. */
export function startClickedElsewhere(target) {
  if (!ui.open || !ui.picking || target.closest?.(".st-pick")) return false;
  ui.picking = false;
  return true;
}

/** Escape closes the innermost thing that is open. */
export function startEscape() {
  if (ui.picking) ui.picking = false;
  else if (ui.adding) ui.adding = null;
  else closeStart();
}

/** Typing or choosing in a field with `data-start-field`. */
export function startField(el) {
  const name = el.dataset.startField;
  const { value } = el;
  ui.command = null;
  if (name === "provider") {
    Object.assign(ui, { provider: value, model: null, sizes: noNumbers(), key: "", keyOpen: false, adding: null, error: null });
    void loadModels();
  } else if (name === "query") {
    if (ui.picking) ui.query = value; // a last word from the field after the choice was made opens nothing
  } else if (name === "key") ui.key = value;
  else if (name === "limit") ui.limit = value.trim();
  else {
    const [where, field] = name.split(".");
    ({ custom: ui.custom, sizes: ui.sizes, draft: ui.draft })[where][field] = NUMBERS.some(([k]) => k === field) ? value.trim() : value;
  }
  repaint();
}

/** Enter in a field does what its form is for. */
export function startEnter(el) {
  const name = el.dataset?.startField;
  if (!name) return null;
  if (name === "query") {
    const first = matches()[0];
    return first ? { dataset: { start: "model", value: first.id } } : null;
  }
  if (ui.adding) return { dataset: { start: `save-${ui.adding}` } };
  if (name === "key" && !custom()) return { dataset: { start: "save-key" } };
  return { dataset: { start: "go" } };
}

// ── drawing ─────────────────────────────────────────────────────────────────

const field = (label, inner, cls = "") => `<label class="st-f ${cls}"><span class="st-l">${esc(label)}</span>${inner}</label>`;
const input = (name, value, { type = "text", hint = "", mode = "" } = {}) =>
  `<input class="st-in" type="${type}" data-start-field="${name}" value="${esc(value ?? "")}" placeholder="${esc(hint)}" ${mode ? `inputmode="${mode}"` : ""} autocomplete="off" spellcheck="false">`;
const button = (act, text, { value = null, cls = "st-b", off = false, title = "" } = {}) =>
  `<button type="button" class="${cls}" data-start="${act}"${value === null ? "" : ` data-value="${esc(value)}"`}${off || ui.busy ? " disabled" : ""}${title ? ` title="${esc(title)}"` : ""}>${esc(ui.busy === act ? "…" : text)}</button>`;
const choice = (act, options, chosen, cls = "st-seg") => `<div class="${cls}">${options.map(([value, text, can = true, title = ""]) =>
  `<button type="button" class="st-c${value === chosen ? " on" : ""}" aria-pressed="${value === chosen}" data-start="${act}" data-value="${esc(value)}"${can ? "" : " disabled"}${title ? ` title="${esc(title)}"` : ""}>${esc(text)}</button>`).join("")}</div>`;
const row = (title, inner) => `<section class="st-row"><h3 class="st-h">${esc(title)}</h3>${inner}</section>`;

/** 1000000 → 1M, 262144 → 262K. */
const size = (n) => (n >= 1e6 ? `${Number((n / 1e6).toFixed(1))}M` : n >= 1000 ? `${Math.round(n / 1000)}K` : String(n));
/** $2 → $2.00, $0.003 → $0.003, unknown → a dash. */
const dollars = (n) => (n === null || n === undefined ? "—" : n === 0 ? "free" : `$${n >= 0.1 ? n.toFixed(2) : Number(n.toPrecision(2))}`);

const numberInputs = (where, from) => `<div class="st-n">${NUMBERS.map(([k, label, hint]) =>
  field(label, input(`${where}.${k}`, from[k], { hint, mode: "decimal" }))).join("")}</div>`;

const numberValues = (m) => `<div class="st-n">${NUMBERS.map(([k, label]) =>
  `<div class="st-f"><span class="st-l">${esc(label)}</span><b class="st-v">${esc(k === "context" ? size(m.context) : dollars(m.price[k]))}</b></div>`).join("")}</div>`;

const note = (text, cls = "") => `<p class="st-note ${cls}">${esc(text)}</p>`;

function matches() {
  const words = ui.query.toLowerCase().split(/\s+/).filter(Boolean);
  return (list().models ?? []).filter((m) => words.every((w) => `${m.id} ${m.name}`.toLowerCase().includes(w)));
}

function modelPicker() {
  const found = matches();
  const { loading, error, models } = list();
  const empty = loading ? "asking for the list…" : error ?? (models?.length ? "no model with that name" : "no models listed: add one with +");
  return `
    <div class="st-pick">
      ${ui.picking
        ? input("query", ui.query, { hint: "search" })
        : `<button type="button" class="st-in st-open${ui.model ? "" : " st-empty"}" data-start="pick">${esc(ui.model ?? (loading ? "asking for the list…" : "choose a model"))}</button>`}
      ${ui.picking ? `
        <div class="st-list">
          ${found.slice(0, SHOWN).map((m) => `
            <button type="button" class="st-m${m.id === ui.model ? " on" : ""}" data-start="model" data-value="${esc(m.id)}">
              <span class="st-mid">${esc(m.id)}</span>
              <span class="st-mp">${esc(m.price.in === null ? "" : `${dollars(m.price.in)} / ${dollars(m.price.out)}`)}</span>
            </button>`).join("") || `<div class="st-none">${esc(empty)}</div>`}
          ${found.length > SHOWN ? `<div class="st-none">${esc(`${found.length - SHOWN} more: keep typing`)}</div>` : ""}
        </div>` : ""}
    </div>`;
}

/** The provider's key: missing, set, or being typed in. */
function keyLine() {
  const p = provider();
  if (!p) return "";
  if (p.key && !p.key_source || ui.keyOpen) {
    return `
      <div class="st-key">
        ${field(p.key && !p.key_source ? `${p.name} needs a key` : `New key for ${p.name}`, input("key", ui.key, { type: "password", hint: "paste it here" }))}
        ${button("save-key", "Save", { off: !ui.key })}
        ${ui.keyOpen ? button("key-open", "Cancel", { cls: "st-x" }) : ""}
      </div>`;
  }
  return `<p class="st-note">${p.key ? `<span class="st-ok">✓</span> Key saved ` : "No key needed "}${
    button("key-open", p.key ? "change" : "add one", { cls: "st-x", off: p.key_source === "environment", title: p.key_source === "environment" ? `${p.key} is set in the environment OpenDyno was started from` : "" })}${
    p.own ? button("remove", "take provider off the list", { cls: "st-x" }) : ""}</p>`;
}

function providerList() {
  if (!ui.providers) return note("asking for the list…");
  const plus = (what) => button("add", "+", { value: what, cls: `st-plus${ui.adding === what ? " on" : ""}`, title: `add a ${what}` });
  const m = model();
  const p = provider();
  return `
    <div class="st-two">
      <div class="st-f"><span class="st-l">Provider</span><div class="st-with">
        <select class="st-in" data-start-field="provider" aria-label="Provider">${ui.providers.map((x) =>
          `<option value="${esc(x.id)}"${x.id === ui.provider ? " selected" : ""}>${esc(x.name)}</option>`).join("")}</select>${plus("provider")}</div></div>
      <div class="st-f"><span class="st-l">Model</span><div class="st-with">${modelPicker()}${plus("model")}</div></div>
    </div>
    ${ui.adding === "provider" ? `
      <div class="st-add">
        <div class="st-three">
          ${field("Name", input("draft.name", ui.draft.name, { hint: "LM Studio" }))}
          ${field("Address", input("draft.base_url", ui.draft.base_url, { hint: "http://localhost:1234/v1" }))}
          ${field("API key", input("key", ui.key, { type: "password", hint: "empty = none" }))}
        </div>
        ${button("save-provider", "Add provider")}
      </div>` : ""}
    ${ui.adding === "model" ? `
      <div class="st-add">
        ${field(`Model name at ${p?.name ?? "the provider"}`, input("draft.id", ui.draft.id, { hint: "qwen3.6:35b" }))}
        ${numberInputs("draft", ui.draft)}
        ${note("Dollars per million tokens. Prices can stay empty.")}
        ${button("save-model", "Add model")}
      </div>` : ""}
    ${ui.adding ? "" : `
      ${m ? (m.context ? numberValues(m) : numberInputs("sizes", ui.sizes)) : ""}
      ${m && !m.context ? note(`${p.name} doesn't say how big this model is. Type it in once.`) : ""}
      ${m?.own ? `<p class="st-note">Typed in by you ${button("remove", "take model off the list", { value: m.id, cls: "st-x" })}</p>` : ""}
      ${list().error && !(p?.key && !p.key_source) ? note(list().error, "st-warn") : ""}
      ${keyLine()}`}`;
}

function customApi() {
  const c = ui.custom;
  const options = [["", "none needed"], ...ui.keyNames.map((n) => [n, n]), [NEW_KEY, "new key…"]];
  return `
    <div class="st-three">
      ${field("Address", input("custom.base_url", c.base_url, { hint: "http://localhost:11434/v1" }))}
      ${field("Model name", input("custom.id", c.id, { hint: "qwen3.6:35b" }))}
      ${field("API key", `<select class="st-in" data-start-field="custom.key">${options.map(([v, text]) =>
        `<option value="${esc(v)}"${v === c.key ? " selected" : ""}>${esc(text)}</option>`).join("")}</select>`)}
    </div>
    ${c.key === NEW_KEY ? field("The key", input("key", ui.key, { type: "password", hint: "paste it here" })) : ""}
    ${numberInputs("custom", c)}
    ${note("Dollars per million tokens. Prices can stay empty.")}`;
}

/** What a setup is worth right now: checked and ready, wrong, or not known. */
function setupLine(s) {
  if (s.checking) return note(`Checking: ${s.checking.step} …`);
  const again = button("check", s.check ? "check again" : "check it", { cls: "st-x" });
  const fresh = s.check?.holds;
  if (s.problem) return `<p class="st-note st-warn">${esc(s.problem)} ${again}</p>`;
  if (!fresh) return `<p class="st-note">${s.check ? "Changed since its last check. " : ""}START checks it first, or ${again}</p>`;
  if (!s.check.ready) return `${s.check.lines.map((line) => note(line, "st-warn")).join("")}<p class="st-note">${again}</p>`;
  return `<p class="st-note"><span class="st-ok">✓</span> Ready: ${esc(s.check.arrived.join(", ").replaceAll("`", ""))}</p>${
    s.helpers.length ? note(s.helpers.map((h) => `${h.id} runs on ${h.model ?? "the model above"}`).join(", ")) : ""}`;
}

function toolsRow() {
  const s = setup();
  const options = ui.setups.map((x) => [x.name, x.name, !x.harness || x.harness === harness(), x.harness && x.harness !== harness() ? `made for ${x.harness}` : ""]);
  const none = ui.setups.length ? [] : [["folder", "My folder", false, "put one into setups/ first: docs/setups.md says how"]];
  return `${choice("tools", [["", "None"], ...options, ...none], ui.tools ?? "")}${s ? setupLine(s) : ""}`;
}

function challengeRow() {
  const ready = readyChallenges();
  if (ready.length < 2) return "";
  return row("Challenge", choice("challenge", ready.map((c) => [c.id, c.name]), ui.challenge ?? ready[0].id));
}

export function renderStart(board) {
  if (!ui.open) return "";
  const running = launchBody(board);
  const body = running ?? `
    ${row("Model", `${choice("tab", [["list", "Provider List"], ["custom", "Custom API"]], ui.tab)}${custom() ? customApi() : providerList()}`)}
    ${row("Harness", choice("harness", [
      ...ui.harnesses.map((h) => [h.id, [h.name, h.version].filter(Boolean).join(" ")]),
      ...COMING.map((name) => [name, name, false, "not yet"]),
    ], harness()))}
    ${row("Helpers at once", choice("helpers", HELPERS, ui.helpers ?? usual(), "st-seg st-many"))}
    ${row("Tools", toolsRow())}
    ${challengeRow()}
    ${row("Spend limit", `<div class="st-limit"><span class="st-l">$</span>${input("limit", ui.limit, { hint: priced() ? "no limit" : "needs prices", mode: "decimal" })}</div>`)}
    ${ui.error ? `<p class="st-err" role="alert">${esc(ui.error)}</p>` : ""}
    <div class="st-foot">
      ${button("command", "Copy as command", { off: !chosen() })}
      ${button("go", "START", { cls: "st-go", off: !chosen() })}
    </div>
    ${ui.command ? `<code class="st-cmd">${esc(ui.command)}</code>${note(ui.copied ? "Copied. Run it in the OpenDyno folder." : "Copy it from here and run it in the OpenDyno folder.")}` : ""}`;
  return `
    <div class="modal-scrim" data-start-scrim="1">
      <div class="modal st" role="dialog" aria-modal="true" aria-label="Start a run">
        <div class="st-top"><h2 class="st-title">Start a run</h2><button type="button" class="st-x" data-start="close" aria-label="close">esc</button></div>
        ${body}
      </div>
    </div>`;
}
