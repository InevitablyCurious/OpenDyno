// PROVIDERS — where a run's model comes from: the providers OpenDyno ships with
// (config/providers.json), what someone added with "+" (config/providers.local.json,
// never committed), or a custom API typed in for one run. Every one of them is the
// same standard endpoint, and every one ends as a model card (harness/model_card.py).
//
// A provider lists its models itself, at `<base_url>/models`. Size and prices are
// read from that list where it states them; where it doesn't, the person fills them
// in once and they stay with the model.

import { promises as fs } from "node:fs";
import { join } from "node:path";
import { KEY_NAME, keyNames, keySource, readKey } from "./env-file.mjs";

const SHIPPED = join("config", "providers.json");
const OWN = join("config", "providers.local.json");
/** The provider part of a custom API's model name. */
const CUSTOM = "custom";
const LIST_TIMEOUT_MS = 10_000;
/** A provider's list is asked for again after this long. */
const LIST_FRESH_MS = 10 * 60_000;

const refuse = (code, reason) => ({ ok: false, code, reason });
const text = (v) => (typeof v === "string" ? v.trim() : "");
const whole = (v) => (Number.isInteger(v) && v > 0 ? v : null);

// ── the files ───────────────────────────────────────────────────────────────

async function readJson(path, missing) {
  try {
    return JSON.parse(await fs.readFile(path, "utf8"));
  } catch (err) {
    if (err?.code === "ENOENT") return missing;
    throw new Error(`${path} can't be read: ${err?.message ?? err}`);
  }
}

async function readOwn(benchRoot) {
  const raw = await readJson(join(benchRoot, OWN), {});
  return {
    providers: Array.isArray(raw?.providers) ? raw.providers : [],
    models: raw?.models && typeof raw.models === "object" ? raw.models : {},
  };
}

async function writeOwn(benchRoot, own) {
  const path = join(benchRoot, OWN);
  const tmp = `${path}.${process.pid}.tmp`;
  await fs.writeFile(tmp, JSON.stringify(own, null, 2) + "\n");
  await fs.rename(tmp, path);
}

/** Every provider, shipped ones first. */
async function allProviders(benchRoot) {
  const shipped = (await readJson(join(benchRoot, SHIPPED), { providers: [] })).providers;
  const { providers } = await readOwn(benchRoot);
  return [...shipped.map((p) => ({ ...p, own: false })), ...providers.map((p) => ({ ...p, own: true }))];
}

// ── reading what a provider says about a model ──────────────────────────────

/** Dollars per million tokens from a per-token price; a router's "it depends" (-1) is unknown. */
function perMillion(v) {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v) * 1e6;
  return Number.isFinite(n) && n >= 0 ? Number(n.toPrecision(12)) : null;
}

/** A row of a `/models` list as OpenDyno uses it, or null for one a run can't use. */
export function modelRow(raw) {
  const id = text(raw?.id);
  if (!id) return null;
  // The agent works through tool calls and answers in text. Only a list that says
  // it can't do one of the two rules a model out; most lists say nothing.
  if (Array.isArray(raw.supported_parameters) && raw.supported_parameters.length && !raw.supported_parameters.includes("tools")) return null;
  if (Array.isArray(raw.endpoint_capabilities) && !raw.endpoint_capabilities.includes("chat_completions")) return null;
  const answers = raw.architecture?.output_modalities ?? raw.output_modalities;
  if (Array.isArray(answers) && !answers.includes("text")) return null;
  const p = raw.pricing ?? {};
  return {
    id,
    name: text(raw.name) || id,
    context: whole(raw.context_length) ?? whole(raw.context_window) ?? whole(raw.max_model_len),
    output: whole(raw.top_provider?.max_completion_tokens) ?? whole(raw.max_output_tokens) ?? whole(raw.max_completion_tokens),
    price: {
      in: perMillion(p.prompt),
      out: perMillion(p.completion),
      cache_read: perMillion(p.input_cache_read),
      cache_write: perMillion(p.input_cache_write),
    },
  };
}

const lists = new Map();

/** For tests, and after a key was changed: ask the provider again next time. */
export function forgetLists() {
  lists.clear();
}

async function fetchList(provider, { benchRoot, env }) {
  const url = `${provider.base_url}/models`;
  const headers = { accept: "application/json" };
  const key = provider.key ? await readKey(provider.key, { benchRoot, env }) : null;
  if (key) headers.authorization = `Bearer ${key}`;
  let res;
  try {
    res = await fetch(url, { headers, signal: AbortSignal.timeout(LIST_TIMEOUT_MS) });
  } catch (err) {
    return refuse("provider_unreachable", `${provider.name} doesn't answer at ${url} (${err?.cause?.code ?? err?.name ?? err})`);
  }
  if (res.status === 401 || res.status === 403) {
    return refuse("provider_key", provider.key
      ? `${provider.name} doesn't accept the key ${provider.key}${key ? "" : ": it isn't set yet"}`
      : `${provider.name} wants a key`);
  }
  const rows = res.ok ? await res.json().then((d) => d?.data, () => null) : null;
  if (!Array.isArray(rows)) return refuse("provider_list", `${provider.name} gave no list of models at ${url} (HTTP ${res.status})`);
  const only = provider.only ?? {};
  const wanted = rows.filter((r) => Object.entries(only).every(([k, v]) => r?.[k] === v));
  return { ok: true, models: wanted.map(modelRow).filter(Boolean) };
}

/**
 * A provider's models: its own list, with the ones added by hand on top. A provider that
 * doesn't answer still offers those, and `error` says why the rest is missing.
 */
export async function readModels(providerId, { benchRoot, env = process.env } = {}) {
  const provider = (await allProviders(benchRoot)).find((p) => p.id === providerId);
  if (!provider) return refuse("provider_unknown", `there is no provider "${providerId}"`);
  let held = lists.get(providerId);
  if (!held || Date.now() - held.at > LIST_FRESH_MS) {
    held = { at: Date.now(), list: await fetchList(provider, { benchRoot, env }) };
    // A failed look is not remembered: the next one may find it running.
    if (held.list.ok) lists.set(providerId, held);
  }
  const added = (await readOwn(benchRoot)).models[providerId] ?? [];
  const mine = new Set(added.map((m) => m.id));
  return {
    ok: true,
    provider: providerId,
    models: [
      ...added.map((m) => ({ name: m.id, output: null, ...m, own: true })),
      ...(held.list.ok ? held.list.models.filter((m) => !mine.has(m.id)).map((m) => ({ ...m, own: false })) : []),
    ],
    error: held.list.ok ? null : held.list.reason,
  };
}

/** The Provider List, and the key names a custom API can choose from. */
export async function readProviders({ benchRoot, env = process.env } = {}) {
  const providers = await Promise.all((await allProviders(benchRoot)).map(async (p) => ({
    id: p.id,
    name: p.name,
    base_url: p.base_url,
    key: p.key ?? null,
    key_source: p.key ? await keySource(p.key, { benchRoot, env }) : null,
    own: p.own,
  })));
  return { ok: true, providers, key_names: await keyNames({ benchRoot, env }) };
}

// ── checking what someone typed ─────────────────────────────────────────────

/** An address as the endpoint's base: no `/chat/completions`, no slash at the end. */
export function cleanAddress(raw) {
  const typed = text(raw);
  let url;
  try {
    url = new URL(typed);
  } catch {
    url = null;
  }
  if (!url || !/^https?:$/.test(url.protocol)) {
    return refuse("address", typed
      ? `"${typed}" is not an address. It starts with http:// or https://, like http://localhost:11434/v1`
      : "the address is missing");
  }
  if (url.username || url.password || url.search || url.hash) {
    return refuse("address", "the address holds only the address: no login, no ? and no #");
  }
  return { ok: true, base_url: `${url.origin}${url.pathname}`.replace(/\/+$/, "").replace(/\/(chat\/completions|models)$/, "") };
}

function cleanKeyName(raw) {
  const name = text(raw);
  if (!name) return { ok: true, key: null };
  return KEY_NAME.test(name)
    ? { ok: true, key: name }
    : refuse("key_name", "a key's name is letters, digits and _, like MY_API_KEY. The key itself doesn't go here.");
}

function cleanModelId(raw) {
  const id = text(raw);
  if (!id) return refuse("model", "the model name is missing");
  return /\s/.test(id) ? refuse("model", "a model name has no spaces in it") : { ok: true, id };
}

/** Context, longest answer and prices, as numbers or as "not known" (null). */
function cleanNumbers(raw) {
  const out = { context: null, output: null, price: {} };
  for (const field of ["context", "output"]) {
    const v = raw?.[field];
    if (v === null || v === undefined || v === "") continue;
    if (!whole(Number(v))) return refuse(field, `${field} is a whole number of tokens, like 131072`);
    out[field] = Number(v);
  }
  const names = { in: "in", out: "out", cache_read: "cache read", cache_write: "cache write" };
  for (const [field, name] of Object.entries(names)) {
    const v = raw?.price?.[field];
    if (v === null || v === undefined || v === "") {
      out.price[field] = null;
      continue;
    }
    const n = Number(v);
    if (!Number.isFinite(n) || n < 0) return refuse("price", `the price for ${name} is dollars per million tokens, like 0.25, or empty`);
    out.price[field] = n;
  }
  return { ok: true, ...out };
}

const NO_CONTEXT = "how many tokens fit into the model at once? Its provider doesn't say, so the context has to be typed in";

// ── "+" ─────────────────────────────────────────────────────────────────────

/** Add a provider, or change one that was added before (same name). */
export async function addProvider(raw, { benchRoot } = {}) {
  const name = text(raw?.name);
  const id = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
  if (!id) return refuse("provider_name", "the provider needs a name");
  if (id === CUSTOM) return refuse("provider_name", `"${name}" is what a custom API is called; take another name`);
  const address = cleanAddress(raw?.base_url);
  if (!address.ok) return address;
  const key = cleanKeyName(raw?.key);
  if (!key.ok) return key;
  if ((await allProviders(benchRoot)).some((p) => p.id === id && !p.own)) {
    return refuse("provider_name", `${name} is on the list already`);
  }
  const own = await readOwn(benchRoot);
  const before = own.providers.find((p) => p.id === id) ?? {};
  const provider = { ...before, id, name, base_url: address.base_url, key: key.key };
  own.providers = [...own.providers.filter((p) => p.id !== id), provider];
  await writeOwn(benchRoot, own);
  lists.delete(id);
  return { ok: true, provider: id };
}

/** Add a model to a provider, or change one that was added before. */
export async function addModel(raw, { benchRoot } = {}) {
  const provider = (await allProviders(benchRoot)).find((p) => p.id === raw?.provider);
  if (!provider) return refuse("provider_unknown", `there is no provider "${raw?.provider ?? ""}"`);
  const model = cleanModelId(raw?.id);
  if (!model.ok) return model;
  const numbers = cleanNumbers(raw);
  if (!numbers.ok) return numbers;
  if (!numbers.context) return refuse("context", NO_CONTEXT);
  const own = await readOwn(benchRoot);
  const { ok: _ok, ...saved } = numbers;
  own.models[provider.id] = [{ id: model.id, ...saved }, ...(own.models[provider.id] ?? []).filter((m) => m.id !== model.id)];
  await writeOwn(benchRoot, own);
  return { ok: true, provider: provider.id, model: model.id };
}

/** Take an own provider (with its models) or an own model off the list again. */
export async function removeOwn({ provider, model = null }, { benchRoot } = {}) {
  const own = await readOwn(benchRoot);
  if (model === null) {
    if (!own.providers.some((p) => p.id === provider)) return refuse("provider_unknown", "only a provider you added can be taken off the list");
    own.providers = own.providers.filter((p) => p.id !== provider);
    delete own.models[provider];
  } else {
    const kept = (own.models[provider] ?? []).filter((m) => m.id !== model);
    if (kept.length === (own.models[provider] ?? []).length) return refuse("model_unknown", "only a model you added can be taken off the list");
    if (kept.length) own.models[provider] = kept;
    else delete own.models[provider];
  }
  await writeOwn(benchRoot, own);
  lists.delete(provider);
  return { ok: true };
}

// ── the model card ──────────────────────────────────────────────────────────

/**
 * The card of the model a start names, or a refusal in plain words.
 *   { provider, id }                               a model from the Provider List
 *   { base_url, id, key?, context, output?, price? }   a custom API
 */
export async function modelCard(raw, { benchRoot, env = process.env } = {}) {
  const model = cleanModelId(raw?.id);
  if (!model.ok) return model;
  let source;
  if (raw?.base_url !== undefined) {
    const address = cleanAddress(raw.base_url);
    if (!address.ok) return address;
    const key = cleanKeyName(raw.key);
    if (!key.ok) return key;
    const numbers = cleanNumbers(raw);
    if (!numbers.ok) return numbers;
    source = { id: CUSTOM, name: new URL(address.base_url).host, base_url: address.base_url, key: key.key, model: numbers };
  } else {
    const provider = (await allProviders(benchRoot)).find((p) => p.id === raw?.provider);
    if (!provider) {
      return refuse("provider_unknown", raw?.provider ? `there is no provider "${raw.provider}"` : "no model was chosen");
    }
    const list = await readModels(provider.id, { benchRoot, env });
    const found = list.models.find((m) => m.id === model.id);
    if (!found) return refuse("model_unknown", list.error ?? `${provider.name} has no model "${model.id}"`);
    source = { ...provider, key: provider.key ?? null, model: found };
  }
  if (!source.model.context) return refuse("context", NO_CONTEXT);
  if (source.key && !(await keySource(source.key, { benchRoot, env }))) {
    return refuse("key_missing", `${source.name} needs a key: ${source.key} is not set yet`);
  }
  return {
    ok: true,
    card: {
      provider: source.id,
      provider_name: source.name,
      base_url: source.base_url,
      key: source.key,
      model: model.id,
      context: source.model.context,
      output: source.model.output ?? null,
      price: source.model.price,
    },
  };
}

/** Is there enough to work out what a run costs? */
export const hasPrice = (card) => card.price.in !== null && card.price.out !== null;
