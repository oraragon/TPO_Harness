import './style.css';
import { data } from './data';
import { apply, newGame } from './game';

let state = newGame();
let debug = false;

const app = document.querySelector<HTMLElement>('#app')!;

function button(label: string, onClick: () => void): HTMLButtonElement {
  const element = document.createElement('button');
  element.textContent = label;
  element.addEventListener('click', () => {
    onClick();
    draw();
  });
  return element;
}

function draw(): void {
  const title = document.createElement('h1');
  title.textContent = data.title;
  const status = document.createElement('p');
  status.textContent = `Score ${state.score} · Energy ${state.energy} · Power ${state.power}`;
  const actions = data.actions.map((action) =>
    button(data.labels[action], () => (state = apply(state, action))),
  );
  const toggle = button(data.labels.debug, () => (debug = !debug));
  toggle.className = 'debug';
  const panel = document.createElement('pre');
  panel.hidden = !debug;
  panel.textContent = JSON.stringify(state, null, 2);
  app.replaceChildren(title, status, ...actions, toggle, panel);
}

draw();
