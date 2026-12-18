import './style.css';
import { data } from './data';

const app = document.querySelector<HTMLElement>('#app')!;

const title = document.createElement('h1');
title.textContent = data.title;
app.replaceChildren(title);
