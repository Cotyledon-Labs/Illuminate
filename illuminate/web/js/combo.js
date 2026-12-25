// A search box over a long list of names: type any words of a name, then click it or press Enter. The field holds
// either one of the names or nothing.

import { esc } from './format.js';

// The names that hold every word of `query`.
export function matches(names, query) {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  return names.filter((name) => words.every((word) => name.toLowerCase().includes(word)));
}

// `bare` leaves out the visible label, for a box whose heading already names it; `label` still names the field.
export function comboHtml(id, label, value = '', { bare = false, placeholder = 'Type to search' } = {}) {
  return `<div class="combo" data-hold>${bare ? '' : `<label for="${id}">${esc(label)}</label>`}` +
    `<input id="${id}" type="search" role="combobox" autocomplete="off" spellcheck="false" placeholder="${esc(placeholder)}"${
      bare ? ` aria-label="${esc(label)}"` : ''} value="${esc(value)}">` +
    `<ul id="${id}List" role="listbox" hidden></ul></div>`;
}

// `onPick(name)` runs when the choice changes; '' when the user empties the field.
export function mountCombo(root, id, names, onPick) {
  const input = root.querySelector('#' + id);
  const list = root.querySelector(`#${id}List`);
  if (!input || !list) return;
  if (list.hidden === false) return; // a reload while the user searches: the handlers in place know the matches shown
  let chosen = input.value;
  let shown = [];
  let active = 0;
  const draw = () => {
    list.innerHTML = shown.length
      ? shown.map((name, i) => `<li role="option" data-i="${i}"${i === active ? ' class="on" aria-selected="true"' : ''}>${esc(name)}</li>`).join('')
      : '<li class="none">No match</li>';
    list.hidden = false;
    list.children?.[active]?.scrollIntoView?.({ block: 'nearest' });
  };
  const search = (query) => { shown = matches(names, query); active = 0; draw(); };
  const set = (name) => {
    input.value = name;
    list.hidden = true;
    if (name === chosen) return;
    chosen = name;
    onPick(name);
  };
  const pick = (name) => { input.blur?.(); set(name); };
  // Opening shows every name, whatever the field holds, with its text selected so that typing replaces it.
  input.onfocus = input.onclick = () => { if (list.hidden !== false) { input.select?.(); search(''); } };
  input.oninput = () => search(input.value);
  input.onblur = () => set(input.value.trim() ? chosen : '');
  input.onkeydown = (ev) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[ev.key];
    if (!step && ev.key !== 'Enter' && ev.key !== 'Escape') return;
    ev.preventDefault();
    if (step) {
      active = Math.max(0, Math.min(shown.length - 1, active + step));
      draw();
    } else if (ev.key === 'Escape') {
      input.value = chosen;
      pick(chosen);
    } else if (!input.value.trim()) pick('');
    else if (shown[active] !== undefined) pick(shown[active]);
  };
  // mousedown, not click: the field must not lose focus, and so close the list, before the choice is read.
  list.onmousedown = (ev) => {
    ev.preventDefault();
    const name = shown[ev.target.dataset.i];
    if (name !== undefined) pick(name);
  };
}
