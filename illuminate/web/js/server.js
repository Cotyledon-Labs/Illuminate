// The server menu and the tabs that a server's readings can fill.

import { esc } from './format.js';

// A tab needs one of these capabilities. Overview, Analysis and Settings always show.
const NEEDS = { Performance: ['samples'], Tokens: ['requests'], Requests: ['requests'], Memory: ['kv', 'experts'] };

// The tabs to show for the selected server. `all` is the full tab list.
// Before the first probe answers (no capabilities yet) every tab shows, so the page never starts empty.
export function tabsFor(all, info) {
  const caps = info?.capabilities;
  return all.filter((tab) => {
    if (tab === 'Hardware' && info && !info.local) return false; // the readings describe the host, not that server
    return !caps?.length || !NEEDS[tab] || NEEDS[tab].some((c) => caps.includes(c));
  });
}

// The dropdown. One server needs none.
export function selectorHtml(servers, selected) {
  if (!servers || servers.length < 2) return '';
  const options = servers.map((s) => `<option value="${esc(s.id)}"${s.id === selected ? ' selected' : ''}>${esc(s.id)} (${esc(s.type)})</option>`).join('');
  return `<label class="server-pick"><span class="bar-word">Server</span> <select id="serverSelect">${options}</select></label>`;
}

// The model menu, once the server has several models: their average, or one of them.
export function modelSelectorHtml(models, selected) {
  if (!models || models.length < 2) return '';
  const option = (value, text) => `<option value="${esc(value)}"${value === selected ? ' selected' : ''}>${esc(text)}</option>`;
  const options = [option('', 'All models (average)'), ...models.map((name) => option(name, name))].join('');
  return `<label class="server-pick"><span class="bar-word">Model</span> <select id="modelSelect">${options}</select></label>`;
}
