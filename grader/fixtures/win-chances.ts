/**
 * WIN CHANCES THE SPEC ALLOWS (chunk-02): 0.5 at level pips, never falling as the lead grows, under
 * 0.24 at 350 pips to 2, over 0.90 at 1 to 350. "Any function with those properties is fine."
 * Each is a body for the golden's `winProbability`, with `mine` and `theirs` the two pip counts, so
 * the same list feeds the grader's own tests and the planted copies (tools/faults/cube_rows.py).
 */
export const WIN_CHANCES: Record<string, string> = {
  // The one that was failed: a slow logistic (run 1798355261).
  slow: "1 / (1 + Math.exp(0.01 * (mine - theirs)))",
  // About as slow as the spec allows.
  slowest: "1 / (1 + Math.exp(0.0066 * (mine - theirs)))",
  steep: "1 / (1 + Math.exp(0.12 * (mine - theirs)))",
  steepest: "1 / (1 + Math.exp(0.25 * (mine - theirs)))",
  straight: "Math.max(0, Math.min(1, 0.5 + (theirs - mine) / 800))",
  share: "mine + theirs === 0 ? 0.5 : theirs / (mine + theirs)",
  spread: "mine + theirs === 0 ? 0.5 : 1 / (1 + Math.exp(-0.32 * (theirs - mine) / Math.sqrt(mine + theirs)))",
  curve: "0.5 + 0.5 * Math.tanh(0.03 * (theirs - mine))",
  steps: "((d) => (d > 200 ? 0.97 : d > 90 ? 0.8 : d > 5 ? 0.6 : d >= -5 ? 0.5 : d >= -90 ? 0.4 : d >= -200 ? 0.25 : 0.03))(theirs - mine)",
};
