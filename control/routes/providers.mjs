// BENCH CONTROL PLANE — PROVIDERS, MODELS, KEYS and RESULTS. Each entry is
// { method, path, handle(req, res, url) }; paths are wire contract with the board and
// with scripts/run.py.

import {
  addModel,
  addProvider,
  forgetLists,
  readModels,
  readProviders,
  removeOwn,
} from "../providers.mjs";
import { writeKey } from "../env-file.mjs";
import { readResults } from "../results.mjs";
import { readRunState } from "../runstate.mjs";
import { BENCH_ROOT, RUNS_ROOT } from "../state.mjs";
import { readHarnesses, usualHelpers } from "../lib/validate.mjs";
import { sendJson, readBody } from "../lib/http.mjs";

const here = { benchRoot: BENCH_ROOT };
const body = async (req) => JSON.parse((await readBody(req)) || "{}");
const answer = (res, out) => sendJson(res, out.ok ? 200 : 400, out);

export const routes = [
  // What a start can choose from: the Provider List, each with where its key is set (never
  // the key), the key names a custom API can use, the harnesses, and how many helpers a
  // start gets that doesn't say.
  {
    method: "GET",
    path: "/api/providers",
    handle: async (req, res) => sendJson(res, 200, { ...(await readProviders(here)), harnesses: await readHarnesses(), helpers: await usualHelpers() }),
  },
  // "+": add a provider, or change one added before.
  { method: "POST", path: "/api/providers", handle: async (req, res) => answer(res, await addProvider(await body(req), here)) },
  // One provider's models, asked from the provider itself.
  {
    method: "GET",
    path: "/api/models",
    handle: async (req, res, url) => answer(res, await readModels(url.searchParams.get("provider"), here)),
  },
  // "+": add a model to a provider, or change one added before.
  { method: "POST", path: "/api/models", handle: async (req, res) => answer(res, await addModel(await body(req), here)) },
  // Take something added with "+" off the list: { provider } or { provider, model }.
  { method: "POST", path: "/api/providers/remove", handle: async (req, res) => answer(res, await removeOwn(await body(req), here)) },
  {
    // ── POST /api/keys ── { name, key }: a provider's key, typed in on the start
    // screen and written into .env. POST only, loopback only, and only the name and
    // the place ever come back.
    method: "POST",
    path: "/api/keys",
    async handle(req, res) {
      const { name, key } = await body(req);
      const out = await writeKey(name, key, here);
      if (out.ok) forgetLists();
      answer(res, out);
    },
  },
  {
    // ── GET /api/results ── one row per run, newest first (results.mjs).
    method: "GET",
    path: "/api/results",
    async handle(req, res) {
      const live = (await readRunState({ runsRoot: RUNS_ROOT })).runs ?? [];
      sendJson(res, 200, { ok: true, results: await readResults(RUNS_ROOT, { live }) });
    },
  },
];
