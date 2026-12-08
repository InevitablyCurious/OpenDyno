// The compaction mode vocabulary — one source for the control plane. The
// harness's harness/compaction_mode.py is the Python twin; they cannot import
// each other, so the strings must stay identical.
export const COMPACTION_MODES = ["off", "after-build", "every-idle"];

const LEGACY = new Map([[true, "after-build"], [false, "off"]]);

// null/undefined -> null ("absent" — the server's context-window default
// decides). A known mode string or a legacy bool -> the mode. Anything else ->
// { ok: false } so the caller refuses the mode BY NAME, never coerces.
export function normalizeCompact(value) {
  if (value === undefined || value === null) return { ok: true, value: null };
  if (LEGACY.has(value)) return { ok: true, value: LEGACY.get(value) };
  if (typeof value === "string" && COMPACTION_MODES.includes(value)) {
    return { ok: true, value };
  }
  return {
    ok: false,
    reason:
      `unknown compaction mode ${JSON.stringify(value)} — expected "off", ` +
      `"after-build", or "every-idle"`,
  };
}
