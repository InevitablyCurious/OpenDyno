// THE LAUNCH — what happens after START: the checks, the start, then what the board sees
// of the new run. Every row is a real observation; one that hasn't happened yet waits.

import { esc } from "../board.js";

/** A row's state. `waiting` is never drawn as a pass. */
const ROW = { waiting: "pending", going: "running", ok: "pass", bad: "fail" };

let launch = null;

/** Forget the launch on screen. The run itself goes on. */
export function launchDone() {
  launch = null;
}

async function post(path, body) {
  const res = await fetch(path, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
  const data = await res.json().catch(() => null);
  if (!data) throw new Error(`${path} gave no readable answer (HTTP ${res.status})`);
  return data;
}

/**
 * Which buttons fix a refused check: failures grouped by the tool that repairs them.
 * Failures without a tool are still listed.
 */
export function remedyPlan(failed) {
  const byTool = new Map();
  const unfixable = [];
  for (const c of failed) {
    const r = c?.remedy;
    if (!r?.id) {
      unfixable.push(c); // nothing on this installation repairs it
      continue;
    }
    if (!byTool.has(r.id)) byTool.set(r.id, { ...r, checks: [] });
    byTool.get(r.id).checks.push(c);
  }
  return { remedies: [...byTool.values()], unfixable };
}

/** Check a setup and wait for the end of it: what is wrong with it, or null. */
async function checkSetup(name, tell) {
  const went = await post("/api/setups/check", { name });
  if (!went.ok) return went.reason;
  for (;;) {
    const s = (await fetch("/api/setups").then((r) => r.json())).setups?.find((x) => x.name === name);
    if (!s) return `${name} is gone`;
    if (!s.checking) return s.check?.ready ? null : (s.check?.lines ?? ["the check gave no answer"]).join("\n");
    tell(s.checking.step);
    await new Promise((r) => setTimeout(r, 1000));
  }
}

/**
 * Checks first, then the setup unless it is known to be ready as it is now, then the preview for its
 * token, then the start; stops at the first no.
 */
export async function launchRun(wanted, repaint, setup = null) {
  const mine = (launch = {
    model: wanted.model.id, checks: { state: ROW.going }, start: { state: ROW.waiting }, run: null,
    ...(setup ? { tools: { state: ROW.waiting } } : {}),
  });
  const step = (name, state, detail) => { mine[name] = { state, detail }; repaint(); };
  repaint();
  try {
    const pf = await post("/api/preflight", { model: wanted.model });
    if (pf.ok === false) return step("checks", ROW.bad, pf.reason);
    const failed = (pf.checks ?? []).filter((c) => c.status !== "pass");
    if (pf.verdict !== "go") {
      Object.assign(mine, remedyPlan(failed));
      return step("checks", ROW.bad, failed.map((c) => `${c.id ?? c.name}: ${c.detail ?? "failed"}`).join(" · "));
    }
    step("checks", ROW.ok, `${(pf.checks ?? []).length} passed`);
    if (setup) {
      step("tools", ROW.going);
      // Only a READY is remembered: what was wrong may be put right outside the folder, like a key.
      const ready = setup.check?.holds && setup.check.ready;
      const wrong = ready ? null : await checkSetup(setup.name, (s) => step("tools", ROW.going, s));
      if (wrong !== null) return step("tools", ROW.bad, wrong);
      step("tools", ROW.ok, `${setup.name}: everything arrives`);
    }
    step("start", ROW.going);
    const seen = await post("/api/run/preview", wanted);
    if (!seen.ok) return step("start", ROW.bad, seen.reason);
    const went = await post("/api/run/start", { ...wanted, confirm: seen.token });
    if (!went.ok) return step("start", ROW.bad, [went.reason, went.log_tail].filter(Boolean).join("\n"));
    mine.run = went.run;
    step("start", ROW.ok, "the run is going");
  } catch (err) {
    step(["checks", "tools", "start"].find((name) => mine[name]?.state === ROW.going) ?? "start", ROW.bad, String(err?.message ?? err));
  }
}

/** The rows, the last two read off the board: one account of the run, not two. */
export function launchRows(board) {
  if (!launch) return [];
  const view = launch.run ? board?.by_cell?.[launch.run]?.run ?? {} : {};
  const over = ["failed", "complete"].includes(view.state);
  const seen = (it, detail, waitingFor) => {
    if (!launch.run) return { state: ROW.waiting };
    if (it) return { state: ROW.ok, detail };
    return over ? { state: ROW.bad, detail: "the run ended before this" } : { state: ROW.going, detail: waitingFor };
  };
  return [
    { label: "Checks", ...launch.checks },
    ...(launch.tools ? [{ label: "Tools", ...launch.tools }] : []),
    { label: "Start", ...launch.start },
    { label: "Agent ready", ...seen(view.session_id, null, "its container is starting") },
    { label: "Model answers", ...seen(view.phase, null, "the first answer can take a while") },
  ];
}

// Whole class names: the style-coverage test can't see put-together ones.
const LOOK = {
  pending: ["ck-row ck-pending", `<span class="ck-g ck-pending">·</span>`],
  running: ["ck-row ck-running", `<span class="ck-g ck-spin"></span>`],
  pass: ["ck-row ck-pass", `<span class="ck-g ck-pass">✓</span>`],
  fail: ["ck-row ck-fail", `<span class="ck-g ck-fail">✗</span>`],
};

const checkRow = (r) => `
  <div class="${LOOK[r.state][0]}">
    ${LOOK[r.state][1]}
    <span class="ck-label">${esc(r.label)}</span>
    ${r.detail ? `<span class="ck-detail">${esc(r.detail)}</span>` : ""}
  </div>`;

/** The way out of a refused check: one button per tool, naming what it repairs. */
function remedies() {
  const { remedies: tools = [], unfixable = [] } = launch;
  if (!tools.length && !unfixable.length) return "";
  return `
    <div class="fx-block">
      <span class="fx-head">${tools.length ? "FIX IT FROM HERE" : "NOTHING HERE CAN FIX THIS"}</span>
      ${tools.map((r) => {
        const wired = r.status === "wired";
        const fixes = r.checks.map((c) => c.name).join(", ");
        return `
          <div class="fx-row">
            <button class="btn sm primary" ${wired ? "" : "disabled"} data-preflight-fix="${esc(r.id)}" data-preflight-fix-why="${esc(fixes)}">${esc(r.name)}</button>
            <span class="fx-fixes">fixes ${esc(fixes)}</span>
            ${wired ? "" : `<span class="fx-blocked">${esc(r.blocked_reason ?? "this tool is not available from the board")}</span>`}
          </div>`;
      }).join("")}
      ${unfixable.length ? `<div class="fx-manual">No button for: ${esc(unfixable.map((c) => c.name).join(", "))}. The reason above says what to do.</div>` : ""}
    </div>`;
}

/** The launch as the start screen's body, or null while nothing was launched. */
export function launchBody(board) {
  if (!launch) return null;
  const rows = launchRows(board);
  const bad = rows.some((r) => r.state === ROW.bad);
  return `
    <p class="st-note">${esc(launch.model)}</p>
    <div class="ck-list">${rows.map(checkRow).join("")}</div>
    ${remedies()}
    ${bad && !launch.run ? `<p class="st-note">Nothing was started.</p>` : ""}
    <div class="st-foot"><span></span><button type="button" class="st-b" data-start="close">Close</button></div>`;
}
