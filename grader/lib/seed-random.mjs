// SEEDED RANDOM FOR THE BUILD (Jerry, 2026-12-23: "Seed the dice").
//
// Loaded with `node --import` in front of the build's own start command, so the
// build's Math.random is a fixed sequence from the moment its server starts. The
// same code then always grades the same: the two-round pairs test (12-23) found
// the grader telling different findings of identical code because the build's
// dice were random — a server that ignored its last queued roll passed whenever
// its random roll happened to match (about 1 in 18), and round two told the model
// "that's fixed" of code nobody changed.
//
// It is a sequence, not one number: a server answering many rolls still rolls
// every face, so the checks that a roll is random keep their meaning, and a move
// chooser that calls Math.random still answers differently the second time, so
// the determinism check (G43) still sees it.
//
// mulberry32: small, fast, and well spread over 32 bits. BENCH_RANDOM_SEED
// overrides the seed for a run that wants another fixed sequence.

const fromEnv = Number.parseInt(process.env.BENCH_RANDOM_SEED ?? "", 10);
let state = (Number.isFinite(fromEnv) ? fromEnv : 20261223) >>> 0;

Math.random = function random() {
  state = (state + 0x6d2b79f5) >>> 0;
  let t = state;
  t = Math.imul(t ^ (t >>> 15), t | 1);
  t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
};
