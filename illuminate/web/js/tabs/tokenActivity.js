import { compact } from '../chart.js';
import { fmt } from '../format.js';
import { card } from '../ui.js';

const short = new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric' });
const full = new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
const month = new Intl.DateTimeFormat('en-US', { month: 'short', year: 'numeric' });
const weekdays = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const hour = h => String(h).padStart(2, '0') + ':00';
const weekday = d => (d.getDay() + 6) % 7;
const midnight = ms => new Date(ms).setHours(0, 0, 0, 0);
const add = (map, key, n) => map.set(key, (map.get(key) || 0) + n);

// Local calendar boundaries can be 23 or 25 hours apart. Both passes through a repeated
// hour contribute to that hour's total.
export function activity(minutes, range) {
  const Day = new Map(), Week = new Map(), Month = new Map();
  const hours = Array(24).fill(0), weekdays = Array(7).fill(0);
  const totals = new Map();
  let start = range.all ? range.end * 1000 : range.start * 1000;
  for (const [minute, value] of Object.entries(minutes)) {
    const date = new Date(Number(minute) * 60000);
    if (range.all) start = Math.min(start, date.getTime());
    hours[date.getHours()] += value;
    weekdays[weekday(date)] += value;
    add(totals, date.setHours(0, 0, 0, 0), value);
  }
  const end = midnight(range.end * 1000);
  const date = new Date(midnight(start));
  for (; date <= end; date.setHours(24, 0, 0, 0)) {
    const n = totals.get(date.getTime()) || 0;
    Day.set(date.getTime(), n);
    add(Week, new Date(date.getFullYear(), date.getMonth(), date.getDate() - weekday(date)).getTime(), n);
    add(Month, new Date(date.getFullYear(), date.getMonth(), 1).getTime(), n);
  }
  return { Day, Week, Month, hours, weekdays };
}

function peak(values) {
  return values.reduce((best, n, i) => n > values[best] ? i : best, 0);
}

function columns(values, labels, ticks) {
  const best = peak(values);
  const high = values[best];
  return values.map((n, i) => {
    const label = `${labels[i]} · ${fmt(n)} output tokens`;
    const height = n ? 100 * n / high : 0;
    return `<div class="output-column" title="${label}" aria-label="${label}">
      <i class="${i === best ? 'peak' : ''}" style="height:${height}%;min-height:${n ? 2 : 0}px"></i>
      <small>${ticks[i]}</small></div>`;
  }).join('');
}

function timeline(a, period, output) {
  const keys = [...a[period].keys()], values = [...a[period].values()];
  const labels = keys.map(key => period === 'Month' ? month.format(key) : full.format(key));
  const stride = Math.ceil(keys.length / 7);
  const ticks = keys.map((key, i) => i % stride ? '' : (period === 'Month' ? month : short).format(key));
  const buttons = ['Day', 'Week', 'Month'].map(p =>
    `<button data-period="${p}" aria-pressed="${p === period}" class="${p === period ? 'on' : ''}">${p}</button>`).join('');
  const best = peak(values);
  const average = { Day: 'Daily', Week: 'Weekly', Month: 'Monthly' }[period];
  return card('', `<div class="output-title"><h2>Output tokens</h2><div class="segmented">${buttons}</div></div>
    <div class="output-summary"><span>${average} average <b>${fmt(output / values.length, 0)}</b></span>
    <span>Busiest ${period.toLowerCase()} <b>${output ? labels[best] + ' · ' + fmt(values[best]) : '—'}</b></span></div>
    <div class="output-scroll"><div class="output-bars" style="min-width:max(410px, ${values.length * 9}px)">
    <span class="output-scale">${compact(values[best])}</span>${columns(values, labels, ticks)}</div></div>`);
}

function calendar(a, offset) {
  const months = [...a.Month.keys()];
  const last = new Date(months[months.length - 1]);
  const start = new Date(last.getFullYear(), last.getMonth() - offset - 2, 1);
  const end = new Date(last.getFullYear(), last.getMonth() - offset + 1, 1);
  const date = new Date(start);
  const cells = [];
  let max = 0;
  for (; date < end; date.setHours(24, 0, 0, 0)) {
    const n = a.Day.get(date.getTime());
    max = Math.max(max, n || 0);
    cells.push([date.getTime(), n]);
  }
  const squares = cells.map(([key, n]) => {
    if (n == null) return '<i class="heat-outside"></i>';
    const label = `${full.format(key)} · ${fmt(n)} output tokens`;
    return `<i class="heat-day" data-level="${n ? Math.ceil(4 * Math.sqrt(n / max)) : 0}" title="${label}" aria-label="${label}"></i>`;
  }).join('');
  const names = [0, 1, 2].map(i => month.format(new Date(start.getFullYear(), start.getMonth() + i, 1)));
  return card('', `<div class="output-title"><h2>Daily output</h2><div class="heat-nav">
    <button data-months="${offset + 3}" aria-label="Previous three months" ${offset + 3 >= months.length ? 'disabled' : ''}>‹</button>
    <button data-months="${offset - 3}" aria-label="Next three months" ${offset === 0 ? 'disabled' : ''}>›</button></div></div>
    <div class="heat-months">${names.map(n => `<span>${n}</span>`).join('')}</div>
    <div class="heat-grid" style="--weeks:${Math.ceil((weekday(start) + cells.length) / 7)}">
    ${weekdays.map((w, i) => `<small>${i % 2 ? '' : w}</small>`).join('')}
    ${'<i></i>'.repeat(weekday(start))}${squares}</div>
    <div class="heat-key">Less ${[0, 1, 2, 3, 4].map(i => `<i data-level="${i}"></i>`).join('')} More</div>`);
}

function patterns(a) {
  const hourLabels = a.hours.map((_, h) => hour(h));
  const chart = (title, values, labels, ticks) => {
    const best = peak(values);
    const result = values[best] ? `${labels[best]} · ${compact(values[best])}` : '—';
    return `<div><div class="output-summary">${title} <b>${result}</b></div>
      <div class="output-bars">${columns(values, labels, ticks)}</div></div>`;
  };
  return card('Output by local time', `<div class="output-patterns">
    ${chart('Peak hour', a.hours, hourLabels, hourLabels.map((h, i) => i % 4 ? '' : h))}
    ${chart('Peak weekday', a.weekdays, weekdays, weekdays)}</div>`);
}

export function activityHtml(data, ui) {
  const a = activity(data.tokens.minutes, data.range);
  const period = ui.tokenPeriod || (a.Day.size <= 45 ? 'Day' : a.Day.size <= 300 ? 'Week' : 'Month');
  const offset = Math.min(ui.tokenOffset || 0, Math.floor((a.Month.size - 1) / 3) * 3);
  return timeline(a, period, data.tokens.output) + calendar(a, offset) + patterns(a);
}
