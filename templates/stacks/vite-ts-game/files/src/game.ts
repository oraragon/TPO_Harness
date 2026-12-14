import { data } from './data';

export type Action = (typeof data.actions)[number];

export interface State {
  score: number;
  energy: number;
  power: number;
}

export function newGame(): State {
  return { score: 0, energy: data.startEnergy, power: data.startPower };
}

/** The next state. An action that is not possible leaves the state as it was. */
export function apply(state: State, action: Action): State {
  switch (action) {
    case 'tap':
      if (state.energy === 0) return state;
      return { ...state, score: state.score + state.power, energy: state.energy - 1 };
    case 'rest':
      return { ...state, energy: Math.min(data.maxEnergy, state.energy + data.restEnergy) };
    case 'upgrade':
      if (state.score < data.upgradeCost) return state;
      return { ...state, score: state.score - data.upgradeCost, power: state.power + 1 };
  }
}
