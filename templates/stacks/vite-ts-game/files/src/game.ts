/** The game state. Empty until the first issue adds what the design needs. */
export type State = Record<string, never>;

export function newGame(): State {
  return {};
}
