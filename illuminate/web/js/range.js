import { RANGES, rangeLabel } from './format.js';

export function readRange(params) {
  if (params.get('all') === 'true') return { all: true };
  const start = Number(params.get('start'));
  const end = Number(params.get('end'));
  if (params.get('start') && start >= 0 && start < end && end <= 1e10) return { start, end };
  const hours = Number(params.get('hours'));
  if (params.get('start') && !params.has('end') && start >= 0 && start < Date.now() / 1000) return { start };
  if (RANGES.includes(hours) && end > 0 && end <= 1e10) return { hours, end };
  return { hours: RANGES.includes(hours) ? hours : 1 };
}

function localTime(seconds) {
  const date = new Date(seconds * 1000);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

export function rangeText(range) {
  if (range.all) return 'All time';
  if (range.hours) return rangeLabel(range.hours) + (range.end ? ' ending ' + localTime(range.end).replace('T', ' ') : '');
  if (!range.end) return 'Since ' + localTime(range.start).replace('T', ' ');
  return [range.start, range.end].map(t => localTime(t).replace('T', ' ')).join(' – ');
}

export function mountRange($, state, select) {
  const dialog = $('rangeDialog');
  const from = $('rangeFrom');
  const to = $('rangeTo');
  const error = $('rangeError');
  from.max = to.max = localTime(1e10);
  from.min = to.min = localTime(0);
  $('ranges').onclick = () => {
    const { range } = state;
    const end = range.end ?? Date.now() / 1000;
    from.value = range.hours && range.end ? '' : localTime(range.start ?? end - (range.hours || 24) * 3600);
    to.value = range.start != null && !range.end ? '' : localTime(end);
    for (const button of $('presets').children) {
      const active = button.id === 'rangeAll' ? range.all : Number(button.dataset.hours) === range.hours;
      button.setAttribute('aria-pressed', String(!!active));
    }
    error.textContent = '';
    dialog.showModal();
  };
  const choose = range => {
    dialog.close();
    select(range);
  };
  $('rangeCancel').onclick = () => dialog.close();
  $('rangeAll').onclick = () => choose({ all: true });
  $('presets').onclick = ev => {
    const hours = Number(ev.target.dataset.hours);
    if (RANGES.includes(hours)) choose({ hours });
  };
  $('rangeForm').onsubmit = ev => {
    ev.preventDefault();
    const start = Date.parse(from.value) / 1000;
    const end = Date.parse(to.value) / 1000;
    const range = to.value ? { start, end } : { start };
    if (!from.value && to.value) choose({ hours: state.range.hours || 1, end });
    else if (!(start < (range.end ?? Date.now() / 1000))) error.textContent = 'From must be before To.';
    else choose(range);
  };
}
