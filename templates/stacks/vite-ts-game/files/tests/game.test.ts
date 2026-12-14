import { expect, test } from 'vitest';
import { data } from '../src/data';
import { apply, newGame } from '../src/game';

/** A small seeded generator, so a failing run can be repeated. */
function random(seed: number): () => number {
  return () => {
    seed = (seed * 48271) % 2147483647;
    return seed / 2147483647;
  };
}

test('200 random actions keep the state valid', () => {
  const next = random(1);
  let state = newGame();
  for (let step = 0; step < 200; step++) {
    const action = data.actions[Math.floor(next() * data.actions.length)];
    state = apply(state, action);
    const where = `step ${step} (${action})`;
    expect(Object.values(state).every((value) => Number.isInteger(value) && value >= 0), where).toBe(true);
    expect(state.energy, where).toBeLessThanOrEqual(data.maxEnergy);
  }
});

test('a tap turns energy into score', () => {
  expect(apply(newGame(), 'tap')).toEqual({ score: 1, energy: 9, power: 1 });
});
