import { esc, fmt } from '../format.js';
import { card, inputSplit, tiles } from '../ui.js';
import { activityHtml } from './tokenActivity.js';

export function cost(row, rates) {
  if (!rates) return null;
  return ((row.input - row.cached) * rates.input + row.cached * rates.cached + row.output * rates.output) / 1e6;
}

const money = (n) => n > 0 && n < 0.01 ? '<$0.01' : '$' + fmt(n, 2, true);
const percent = (n, total) => total ? 100 * n / total : 0;

function cacheCard(t) {
  const { known: covered, fresh, reuse } = inputSplit(t);
  const measured = covered - t.estimated_input;
  const coverage = percent(covered, t.input);
  const source = t.estimated_input ? 'Includes estimates' : 'Measured';
  const note = t.unknown ? `<p class="muted">${fmt(t.unknown)} input tokens lack cache data. The API estimate uses the new input price for these tokens.</p>` : '';
  const info = t.estimated_input ? `<p>${fmt(t.estimated)} cached tokens are estimated. Request timings cover ${fmt(t.estimated_input - t.rate_input)} input tokens.${t.rate_input ? ` The model’s cumulative hit rate in the same minute covers another ${fmt(t.rate_input)}.` : ''}</p>` : '';
  const mix = covered ? `<div class="cache-line"><strong>${fmt(reuse, 1)}%</strong> of classified input reused</div>
    <div class="stack"><span style="background:var(--amber);width:${reuse}%"></span><span style="background:var(--accent);width:${100 - reuse}%"></span></div>
    <div class="cache-counts"><span>Cached <b>${fmt(t.cached)}</b></span><span>New <b>${fmt(fresh)}</b></span></div>` :
    '<p class="empty">No cache measurements for this range.</p>';
  return card('Cache reuse', mix + `<details data-id="cache-sources"><summary>${fmt(coverage, 2)}% of input classified${covered ? ' · ' + source : ''}</summary>
    <p>Measured directly for ${fmt(measured)} input tokens.</p>${info}${note}</details>`);
}

const fields = { input: 'New input', cached: 'Cached input', output: 'Output' };
function priceForm(model, rates) {
  const inputs = Object.entries(fields).map(([key, label]) => `<label>${label}
    <input type="number" min="0" max="1000000000" required step="any" name="${key}" value="${esc(rates?.[key] ?? '')}"></label>`).join('');
  return `<details data-id="price-${esc(model)}"><summary>${esc(model)} · ${rates ? 'Edit prices' : 'Set prices'}</summary>
    <form class="form-grid" data-model="${esc(model)}">${inputs}<button class="primary">Save prices</button>
    <span role="status" data-live></span></form></details>`;
}

function inputTiles(t) {
  const { known, fresh, reuse, mark } = inputSplit(t);
  if (!known) return [{ label: 'Input tokens', value: fmt(t.input), sub: fmt(t.input / t.count, 0) + ' per request' }];
  return [
    { label: 'New input', swatch: 'blue', value: mark + fmt(fresh),
      sub: t.unknown ? `${fmt(t.unknown)} more unclassified` : fmt(fresh / t.count, 0) + ' per request' },
    { label: 'Cached input', swatch: 'amber', value: mark + fmt(t.cached), sub: `${fmt(reuse, 1)}% of ${t.unknown ? 'classified ' : ''}input` },
  ];
}

export function render(d, { ui = {} } = {}) {
  const t = d.tokens;
  if (!t.count) return card('Tokens', '<p class="empty">No finished requests in this range.</p>');
  const models = Object.entries(t.models).sort((a, b) => b[1].output - a[1].output);
  let subtotal = 0, priced = 0, forms = '';
  const rows = models.map(([model, row]) => {
    const rates = Object.hasOwn(d.token_prices, model) ? d.token_prices[model] : null;
    const estimate = cost(row, rates);
    if (estimate != null) { subtotal += estimate; priced++; }
    forms += priceForm(model, rates);
    const { known, fresh, mark } = inputSplit(row);
    const split = (n) => (known ? mark + fmt(n) : '—');
    const share = percent(row.output, t.output);
    return `<tr data-key="${esc(model)}"><td>${esc(model)}</td><td>${fmt(row.count)}</td><td>${fmt(row.input)}</td>
      <td>${split(fresh)}</td><td>${split(row.cached)}</td><td>${fmt(row.output)}</td>
      <td class="token-share" style="--share:${share}%">${fmt(share, 1)}%</td><td>${estimate == null ? '—' : esc(money(estimate))}</td></tr>`;
  }).join('');
  const summary = tiles([
    { label: 'Total tokens', value: fmt(t.input + t.output), sub: fmt(t.count) + ' finished requests' },
    ...inputTiles(t),
    { label: 'Output tokens', value: fmt(t.output), sub: fmt(t.output / t.count, 0) + ' per request' },
    { label: 'Estimated API cost', value: priced ? money(subtotal) : '—', sub: `${priced} of ${models.length} models priced` },
  ]);
  const notes = (t.missing ? `<p class="amber">Counts are incomplete for ${fmt(t.missing)} requests. Totals include only reported tokens.</p>` : '') +
    (t.unknown && priced ? '<p class="muted">Unclassified input uses the new input price.</p>' : '');
  return summary + `<div class="output-grid">${activityHtml(d, ui)}${cacheCard(t)}</div>` +
    card('By model', `<div class="table-wrap"><table><thead><tr><th>Model</th><th>Requests</th>
    <th>Input</th><th>New input</th><th>Cached input</th><th>Output</th><th>Output share</th><th>Est. API cost</th>
    </tr></thead><tbody>${rows}</tbody></table></div>${notes}
    <h3>API prices · USD per million tokens</h3><p class="muted">Current prices apply to all history for the same model across servers. The estimate excludes unpriced models.</p>${forms}`);
}

export function mount(root, _data, ctx) {
  for (const button of root.querySelectorAll('[data-period], [data-months]')) {
    button.onclick = () => {
      if (button.dataset.period) ctx.ui.tokenPeriod = button.dataset.period;
      else ctx.ui.tokenOffset = Number(button.dataset.months);
      ctx.redraw();
    };
  }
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
