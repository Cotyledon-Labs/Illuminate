import { RANGES, esc, rangeLabel, timeText } from './format.js';

export function readRange(params) {
  const period = Number(params.get('period'));
  if (params.get('period') && period >= 0 && period <= 1e10) return { period };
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

const periodText = p => `${p.version} · ${timeText(p.start)} – ${p.end == null ? 'Now' : timeText(p.end)}`;

export function rangeText(range, data) {
  if (range.period != null) {
    const selected = data?.version_periods?.find(p => p.start === range.period);
    return selected ? periodText(selected) : 'Engine version';
  }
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
  const periods = $('rangePeriod');
  from.max = to.max = localTime(1e10);
  from.min = to.min = localTime(0);
  $('ranges').onclick = () => {
    const choices = state.data?.version_periods || [];
    $('periodPicker').hidden = !choices.length;
    periods.innerHTML = '<option value="" disabled>Choose a version…</option>' + choices.map(p =>
      `<option value="${p.start}">${esc(periodText(p))}</option>`
    ).join('');
    periods.value = String(state.range.period ?? '');
    const range = choices.find(p => p.start === state.range.period) || state.range;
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
  periods.onchange = () => choose({ period: Number(periods.value) });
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
