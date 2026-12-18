import { expect, test } from 'vitest';
import { newGame } from '../src/game';

test('a new game starts from a fresh state', () => {
  expect(newGame()).not.toBe(newGame());
});
