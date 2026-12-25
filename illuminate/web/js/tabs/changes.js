// The Settings changes card of the Analysis tab: the logged changes (newest first, paged), the hidden keys on
// demand, and a draft row for a change that the user adds or edits. `ui` holds { page, pageSize, showHidden,
// draft, note }, so a reload of the tab keeps what was typed. A draft with `old` ({ ts, key }) edits that change.

import { esc, timeText } from '../format.js';
import { valueText } from '../filters.js';
import { card, mountPager, pagerHtml, paginate } from '../ui.js';

export const DEFAULT_PAGING = { page: 0, pageSize: 10 };

// Text that is cut off when too long; mountClips shows all of it on hover or focus.
export const clip = (text, cls) => `<span class="clip ${cls}" tabindex="0">${esc(text)}</span>`;

const button = (cls, attrs, text) => `<button class="${cls}" ${attrs}>${text}</button>`;

const TRASH = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6M10 11v5M14 11v5"/></svg>';

const isEdited = (draft, r) => draft?.old?.ts === r.ts && draft.old.key === r.key;

function changeRow(r) {
  const key = esc(r.key);
  let action = button('ghost', `data-hide="${key}" title="Leave ${key} out of this list"`, 'hide');
  if (r.hidden) action = button('ghost', `data-show="${key}" title="List ${key} again"`, 'unhide');
  else if (r.source === 'user') action = button('ghost', `data-edit="${r.ts}" data-key="${key}"`, 'edit');
  return `<tr${r.hidden ? ' class="is-hidden"' : ''}><td>${esc(timeText(r.ts))}</td><td>${esc(r.source)}</td><td>${clip(r.key, 'key')}</td><td>${clip(valueText(r.value), 'value')}</td><td>${action}</td></tr>`;
}

function draftRow(draft, keys) {
  const input = (id, attrs, value) => `<input id="${id}" ${attrs} value="${esc(value)}" autocomplete="off">`;
  return `<tr class="draft" data-id="draft"><td>${input('chgTime', 'type="datetime-local" aria-label="Time"', draft.time)}</td><td>user</td>` +
    `<td>${input('chgKey', 'list="chgKeys" maxlength="200" placeholder="key" aria-label="Key"', draft.key)}<datalist id="chgKeys">${
      keys.map((k) => `<option value="${esc(k)}"></option>`).join('')}</datalist></td>` +
    `<td>${input('chgValue', 'maxlength="4000" placeholder="what changed" aria-label="Value"', draft.value)}</td>` +
    `<td>${button('primary', 'id="chgSave"', 'save')} ${button('ghost', 'id="chgCancel"', 'cancel')}${
      draft.old ? ' ' + button('ghost trash', 'id="chgDelete" title="Delete this change" aria-label="Delete this change"', TRASH) : ''}</td></tr>`;
}

export function changesBody(d, ui) {
  const changes = d.settings_changes;
  const hiddenRows = changes?.hidden_rows || [];
  const listed = [...(changes?.rows || []), ...(ui.showHidden ? hiddenRows.map((r) => ({ ...r, hidden: true })) : [])]
    .sort((a, b) => b.ts - a.ts);
  const v = paginate(listed, ui);
  const count = new Set(hiddenRows.map((r) => r.key)).size;
  const more = changes?.next_offset != null ? ` The list holds the newest ${changes.next_offset} changes of this period.` : '';
  const tools = `<div class="table-tools">${pagerHtml('chg', v, ui)}<span class="muted">${v.total} changes.${more}</span><span class="push">${
    button('', 'id="chgAdd"', 'add change')} ${
    count ? button('ghost', 'id="chgHidden"', ui.showHidden ? 'hide hidden' : `show hidden (${count})`) : ''}</span></div>`;
  const message = ui.draft?.error || ui.note || (ui.draft?.old ? 'A key name that you have not used yet renames all your rows under the old name.' : '');
  const notice = message ? `<p class="amber">${esc(message)}</p>` : '';
  if (!v.total && !ui.draft) return `${tools}${notice}<p class="empty">No settings changes in this period.</p>`;
  const draft = ui.draft ? draftRow(ui.draft, changes?.user_keys || []) : '';
  // An edit takes the place of its row. A new change, or one whose row is not on this page, comes first.
  const inPlace = v.rows.some((r) => isEdited(ui.draft, r));
  const rows = v.rows.map((r) => (isEdited(ui.draft, r) ? draft : changeRow(r))).join('');
  return `${tools}${notice}<div class="table-wrap"><table class="changes"><thead><tr><th>Time</th><th>Source</th><th>Key</th><th>Value</th><th></th></tr></thead><tbody>${
    inPlace ? '' : draft}${rows}</tbody></table></div>`;
}

export function changesCard(d, ui) {
  return card('Settings changes', `<div id="changes">${changesBody(d, ui)}</div>`);
}

const tooltipOf = (ctx) => ctx.tooltip ?? globalThis.document?.getElementById('tooltip');

export function mountClips(root, ctx) {
  const tip = tooltipOf(ctx);
  for (const el of root.querySelectorAll('.clip')) {
    el.onmouseenter = el.onfocus = () => {
      if (el.scrollWidth <= el.clientWidth) return;
      tip.textContent = el.textContent;
      tip.hidden = false;
      const at = el.getBoundingClientRect();
      const width = ctx.width ?? window.innerWidth;
      tip.style.left = `${Math.max(8, Math.min(width - tip.offsetWidth - 12, at.left))}px`;
      tip.style.top = `${at.bottom + 6}px`;
    };
    el.onmouseleave = el.onblur = () => { tip.hidden = true; };
  }
}

// `time` of a datetime-local field: the local time, to the minute.
function localTime(date) {
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 16);
}

// Why the saved change does not show in the list, or ''.
function unlisted(change, d) {
  if (change.ts < d.range?.start || change.ts > Date.now() / 1000 + 60) return 'Saved. Its time is outside the range shown, so it is not listed.';
  if (d.settings_changes?.hidden?.includes(change.key)) return 'Saved. Its key is hidden, so it shows only with the hidden rows.';
  return '';
}

export function mountChanges(root, d, ctx) {
  const ui = ctx.ui?.changes ?? { ...DEFAULT_PAGING };
  const box = root.querySelector('#changes');
  if (!box) return;
  const redraw = () => {
    const tip = tooltipOf(ctx);
    if (tip) tip.hidden = true; // the text that it belongs to goes away
    box.innerHTML = changesBody(d, ui);
    mountChanges(root, d, ctx);
  };
  if (box.querySelector('#chgSize')) mountPager(box, 'chg', ui, redraw);
  mountClips(box, ctx);
  const hidden = d.settings_changes?.hidden || [];
  const setHidden = async (keys) => { if ((await ctx.save({ hidden_setting_keys: keys })).ok) await ctx.refresh(); };
  for (const b of box.querySelectorAll('[data-hide]')) b.onclick = () => setHidden([...new Set([...hidden, b.dataset.hide])]);
  for (const b of box.querySelectorAll('[data-show]')) b.onclick = () => setHidden(hidden.filter((k) => k !== b.dataset.show));
  const on = (id, run) => { const el = box.querySelector(id); if (el) el.onclick = run; };
  on('#chgHidden', () => { ui.showHidden = !ui.showHidden; ui.page = 0; redraw(); });
  const open = (draft) => {
    ui.draft = draft;
    ui.note = '';
    redraw();
    box.querySelector('#chgKey')?.focus?.();
  };
  on('#chgAdd', () => open(ui.draft && !ui.draft.old ? ui.draft : { time: localTime(new Date()), key: '', value: '' }));
  const listed = [...(d.settings_changes?.rows || []), ...(d.settings_changes?.hidden_rows || [])];
  for (const b of box.querySelectorAll('[data-edit]')) {
    b.onclick = () => {
      const r = listed.find((x) => x.ts === Number(b.dataset.edit) && x.key === b.dataset.key);
      const time = localTime(new Date(r.ts * 1000));
      open({ time, key: r.key, value: valueText(r.value), old: { ts: r.ts, key: r.key }, was: time });
    };
  }
  on('#chgCancel', () => { ui.draft = null; redraw(); });
  if (!ui.draft) return;
  // Sends a change to the server. Returns whether it took it; the draft shows why not.
  const send = async (request) => {
    ui.saving = true; // in `ui`, because a reload during the save mounts the card again
    let reply;
    try {
      reply = await ctx.addChange(request);
    } finally {
      ui.saving = false;
    }
    if (!reply.ok) {
      ui.draft.error = reply.error;
      redraw();
    }
    return reply.ok;
  };
  const save = async () => {
    const draft = ui.draft;
    // The field holds minutes: an edit that leaves it alone keeps the seconds of the row.
    const ts = draft.old && draft.time === draft.was ? draft.old.ts : Date.parse(draft.time) / 1000;
    const change = { ts, key: draft.key.trim(), value: draft.value.trim() };
    if (ui.saving) return;
    if (!(change.ts > 0) || !change.key || !change.value) {
      draft.error = 'Enter a time, a key and a value.';
      redraw();
      return;
    }
    if (!(await send(draft.old ? { ...change, old: draft.old } : change))) return;
    Object.assign(ui, { draft: null, page: draft.old ? ui.page : 0, note: unlisted(change, d) });
    await ctx.refresh();
  };
  on('#chgSave', save);
  on('#chgDelete', async () => {
    const { old, key, value } = ui.draft;
    const confirm = ctx.confirm ?? ((text) => window.confirm(text));
    if (ui.saving || !confirm(`Delete this change?\n\n${key}: ${value}`) || !(await send({ delete: old }))) return;
    ui.draft = null;
    await ctx.refresh();
  });
  for (const [id, field] of [['#chgTime', 'time'], ['#chgKey', 'key'], ['#chgValue', 'value']]) {
    const el = box.querySelector(id);
    if (!el) continue;
    el.oninput = () => { ui.draft[field] = el.value; };
    el.onkeydown = async (ev) => {
      if (ev.key !== 'Enter') return;
      ev.preventDefault();
      await save();
    };
  }
}
