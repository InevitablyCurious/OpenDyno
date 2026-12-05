// Deterministic seeded PRNG + whole-game dice source.
//
// Pure Node ESM, zero dependencies, zero I/O. Two DiceSource instances built
// from the same seed draw the same dice script, so a whole-game driver can be
// replayed exactly from a seed.

// Standard mulberry32: returns a function rng() -> number in [0,1).
// Pure 32-bit integer math, identical across runs/platforms.
export function mulberry32(seed) {
  let a = seed >>> 0;
  return function rng() {
    a = (a + 0x6d2b79f5) | 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export class DiceSource {
  constructor(seed) {
    this._rng = mulberry32(seed);
    this._seed = seed;
    this.script = []; // Array<{ tag: string, dice: number[] }> — recorded in roll order
  }

  // Draw one normal roll: [d1,d2] sorted ascending (doubles allowed, e.g. [4,4]).
  // Records { tag, dice: [lo,hi] } into this.script. Returns a copy of [lo,hi].
  nextRoll(tag) {
    const d1 = 1 + Math.floor(this._rng() * 6);
    const d2 = 1 + Math.floor(this._rng() * 6);
    const dice = [Math.min(d1, d2), Math.max(d1, d2)];
    this.script.push({ tag, dice: dice.slice() });
    return dice.slice();
  }

  // Draw one opening roll: [playerDie, computerDie], NOT sorted (order is
  // meaningful). Doubles/tie allowed. Records { tag: "open", dice: [p,c] }.
  nextOpening() {
    const p = 1 + Math.floor(this._rng() * 6);
    const c = 1 + Math.floor(this._rng() * 6);
    const dice = [p, c];
    this.script.push({ tag: "open", dice: dice.slice() });
    return dice.slice();
  }

  // Return a deep copy of this.script.
  getScript() {
    return this.script.map((s) => ({ tag: s.tag, dice: s.dice.slice() }));
  }
}
