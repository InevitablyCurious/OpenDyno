// BENCH CONTROL PLANE — SETUPS. Each entry is { method, path, handle(req, res, url) };
// paths are wire contract with the board and with scripts/run.py.

import { readBody, sendJson } from "../lib/http.mjs";
import { usualHelpers } from "../lib/validate.mjs";
import { readSetups, startCheck } from "../setups.mjs";

export const routes = [
  // Every setup: what is in it, how its last check came out and whether that still holds,
  // and a check that is going on right now.
  {
    method: "GET",
    path: "/api/setups",
    async handle(req, res) {
      const setups = await readSetups();
      const usual = await usualHelpers({ setupHasHelpers: true });
      sendJson(res, 200, { ok: true, setups: setups.map((s) => ({ ...s, usual_helpers: s.helpers?.length ? usual : null })) });
    },
  },
  // { name }: check it. The answer comes at once; GET /api/setups shows the rest.
  {
    method: "POST",
    path: "/api/setups/check",
    async handle(req, res) {
      const out = await startCheck(JSON.parse((await readBody(req)) || "{}").name);
      sendJson(res, out.ok ? 200 : 400, out);
    },
  },
];
