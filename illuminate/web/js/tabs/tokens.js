import { esc, fmt } from '../format.js';
import { card, tiles } from '../ui.js';

export function cost(row, rates) {
  if (!rates) return null;
  return ((row.input - row.cached) * rates.input + row.cached * rates.cached + row.output * rates.output) / 1e6;
}

const money = (n) => n > 0 && n < 0.01 ? '<$0.01' : '$' + fmt(n, 2, true);
const date = (day) => new Date(day * 86400000).toISOString().slice(0, 10);
const monthName = new Intl.DateTimeFormat('en', { month: 'short', year: 'numeric', timeZone: 'UTC' });
const percent = (n, total) => total ? 100 * n / total : 0;

function bar(label, value, total, color) {
  return `<div class="token-bar"><span>${label}</span><div class="stack"><span style="background:var(--${color});width:${percent(value, total)}%"></span></div><b>${fmt(value, 0)}</b></div>`;
}

function history(days, range, output) {
  // Host readings can predate the server's first request.
  const start = range.all ? Number(Object.keys(days)[0]) : Math.floor(range.start / 86400);
  const end = Math.floor(range.end / 86400);
  const monday = start - (start + 3) % 7;
  const weeks = [], months = new Map();
  let peak = start;
  for (let day = start; day <= end; day++) {
    const n = days[day] || 0;
    if (n > (days[peak] || 0)) peak = day;
    const index = Math.floor((day - monday) / 7);
    weeks[index] = (weeks[index] || 0) + n;
    const month = date(day).slice(0, 7);
    months.set(month, (months.get(month) || 0) + n);
  }
  const max = Math.max(...weeks);
  const columns = weeks.map((value, i) => {
    const first = monday + 7 * i;
    const title = `Week of ${date(first)} · ${fmt(value)} output tokens`;
    let cells = '';
    for (let day = first; day < first + 7; day++) {
      const n = days[day] || 0;
      const label = `${date(day)} · ${fmt(n)} output tokens`;
      cells += day < start || day > end ? '<i class="outside"></i>' :
        `<i title="${label}" aria-label="${label}" style="--intensity:${n ? 0.2 + 0.8 * Math.sqrt(n / days[peak]) : 0}"></i>`;
    }
    return `<div class="token-week"><div title="${title}" aria-label="${title}"><b style="height:${percent(value, max)}%"></b></div>
      <small>${date(first).slice(5)}</small>${cells}</div>`;
  }).join('');
  const monthly = [...months].map(([month, n]) => bar(monthName.format(new Date(month + '-01')), n, output, 'green')).join('');
  const calendar = card('Output by week and day · UTC', `<p class="muted">${date(start)} to ${date(end)}</p>
    <div class="token-calendar"><div class="weekdays">Mon<br>Tue<br>Wed<br>Thu<br>Fri<br>Sat<br>Sun</div>${columns}</div>
    <p class="muted">Weeks start on Monday. Brighter squares show more output. Hover for counts.</p>
    <div class="power-meta"><span>Daily average <b>${fmt(output / (end - start + 1), 0)}</b></span>
    <span>Busiest day <b>${date(peak)} · ${fmt(days[peak] || 0)}</b></span></div>`);
  return { calendar, months: card('Output by month · UTC', `<div class="token-months">${monthly}</div>`) };
}

const fields = { input: 'New input', cached: 'Cached input', output: 'Output' };
function priceForm(model, rates) {
  const inputs = Object.entries(fields).map(([key, label]) => `<label>${label}
    <input type="number" min="0" max="1000000000" required step="any" name="${key}" value="${esc(rates?.[key] ?? '')}"></label>`).join('');
  return `<details data-id="price-${esc(model)}"><summary>${esc(model)} · ${rates ? 'Edit prices' : 'Set prices'}</summary>
    <form class="form-grid" data-model="${esc(model)}">${inputs}<button class="primary">Save prices</button>
    <span role="status" data-live></span></form></details>`;
}

export function render(d) {
  const t = d.tokens;
  if (!t.count) return card('Tokens', '<p class="empty">No finished requests in this range.</p>');
  const models = Object.entries(t.models).sort((a, b) => b[1].output - a[1].output);
  let subtotal = 0, priced = 0, forms = '';
  const rows = models.map(([model, row]) => {
    const rates = Object.hasOwn(d.token_prices, model) ? d.token_prices[model] : null;
    const estimate = cost(row, rates);
    if (estimate != null) { subtotal += estimate; priced++; }
    forms += priceForm(model, rates);
    const share = percent(row.output, t.output);
    return `<tr data-key="${esc(model)}"><td>${esc(model)}</td><td>${fmt(row.count)}</td><td>${fmt(row.input)}</td>
      <td>${fmt(row.cached)}</td><td>${fmt(row.unknown)}</td><td>${fmt(row.output)}</td>
      <td class="token-share" style="--share:${share}%">${fmt(share, 1)}%</td><td>${estimate == null ? '—' : esc(money(estimate))}</td></tr>`;
  }).join('');
  const summary = tiles([
    { label: 'Total tokens', value: fmt(t.input + t.output), sub: fmt(t.count) + ' finished requests' },
    { label: 'Input tokens', value: fmt(t.input), sub: fmt(t.cached) + ' known cached' },
    { label: 'Output tokens', value: fmt(t.output), sub: 'Generated' },
    { label: 'Estimated API cost', value: priced ? money(subtotal) : '—', sub: `${priced} of ${models.length} models priced` },
  ]);
  const total = t.input + t.output;
  const split = bar('New input', t.input - t.cached - t.unknown, total, 'accent') +
    bar('Cached input', t.cached, total, 'amber') + bar('Unknown cache', t.unknown, total, 'muted') +
    bar('Output', t.output, total, 'green');
  const notes = (t.missing ? `<p class="amber">Counts are incomplete for ${fmt(t.missing)} requests. Totals include only reported tokens.</p>` : '') +
    (t.unknown ? '<p class="muted">Unknown cache status counts at the new input price.</p>' : '');
  const { calendar, months } = history(t.days, d.range, t.output);
  return summary + card('By model', `<div class="table-wrap"><table><thead><tr><th>Model</th><th>Requests</th>
    <th>Input</th><th>Of which cached</th><th>Cache unknown</th><th>Output</th><th>Output share</th><th>Est. API cost</th>
    </tr></thead><tbody>${rows}</tbody></table></div>${notes}
    <h3>API prices · USD per million tokens</h3><p class="muted">Current prices apply to all history for the same model across servers. The estimate excludes unpriced models.</p>${forms}`) +
    `<div class="grid">${card('Token breakdown', split)}${months}</div>` + calendar;
}

export function mount(root, _data, ctx) {
  for (const form of root.querySelectorAll('form[data-model]')) {
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      const note = form.querySelector('[role=status]');
      const rates = Object.fromEntries(Object.keys(fields).map((key) => [key, Number(form.elements[key].value)]));
      const prices = { [form.dataset.model]: rates };
      try {
        const result = await ctx.save({ token_prices: prices });
        note.textContent = result.ok ? 'Saved' : result.error;
        if (result.ok) ctx.refresh();
      } catch (error) { note.textContent = error.message; }
    };
  }
}
