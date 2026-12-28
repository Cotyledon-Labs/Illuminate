import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readRange, mountRange, rangeText } from '../../illuminate/web/js/range.js';
import { TABS } from '../../illuminate/web/js/format.js';
import { dashboardQuery, prefetchQueries } from '../../illuminate/web/js/api.js';

test('all tabs keep the same long range without background prefetch', () => {
  assert.equal(rangeText({ all: true }), 'All time');
  for (const range of [{ all: true }, { start: 100, end: 90 * 86400 }]) {
    for (const tab of TABS) {
      const state = { tab, range, filters: { mode: 'active' } };
      const query = new URLSearchParams(dashboardQuery(state));
      assert.deepEqual(readRange(query), range, tab);
      assert.equal(query.has('hours'), false);
      assert.deepEqual(prefetchQueries(state), []);
    }
  }
});

test('links restore valid ranges and ignore invalid timestamps and presets', () => {
  const read = (s) => readRange(new URLSearchParams(s));
  assert.deepEqual(read('all=true'), { all: true });
  assert.deepEqual(read('period=1700000000.125'), { period: 1700000000.125 });
  assert.deepEqual(read('hours=24'), { hours: 24 });
  assert.deepEqual(read('start=0&end=120'), { start: 0, end: 120 });
  for (const bad of ['hours=123', 'start=100&end=10', 'start=NaN&end=1', 'start=10&end=Infinity', 'start=0&end=10000000001', 'end=12', '']) {
    assert.deepEqual(read(bad), { hours: 1 });
  }
});

test('picker uses local dates, validates custom bounds and switches to rolling presets', () => {
  const controls = { ranges: {}, rangeDialog: { showModal() { this.open = true; }, close() { this.open = false; } },
    rangeForm: {}, rangeFrom: {}, rangeTo: {}, rangeCancel: {}, rangeError: {}, rangeAll: {}, presets: {},
    periodPicker: {}, rangePeriod: {} };
  const state = { tab: 'Requests', range: { hours: 6 } };
  const preset = { dataset: { hours: '6' }, setAttribute(k, v) { this[k] = v; } };
  controls.presets.children = [preset, { ...preset, id: 'rangeAll' }];
  mountRange(id => controls[id], state, range => { state.range = range; });
  const { ranges, rangeDialog, rangeForm, rangeFrom, rangeTo, rangeCancel, rangeError, rangeAll, presets } = controls;
  ranges.onclick();
  assert.equal(rangeDialog.open, true);
  assert.equal(controls.periodPicker.hidden, true);
  assert.equal(preset['aria-pressed'], 'true');
  assert.ok(!rangeAll.hidden);
  controls.rangeFrom.value = '';
  controls.rangeForm.onsubmit({ preventDefault() {} });
  assert.equal(state.range.hours, 6);
  rangeCancel.onclick();
  assert.equal(rangeDialog.open, false);
  ranges.onclick();
  const submit = () => rangeForm.onsubmit({ preventDefault() {} });
  rangeFrom.value = rangeTo.value = '2026-01-01T12:00';
  submit();
  assert.match(rangeError.textContent, /before/);
  rangeTo.value = '2026-03-01T12:00';
  submit();
  assert.equal(rangeDialog.open, false);
  assert.ok(state.range.end - state.range.start > 31 * 86400);
  ranges.onclick();
  rangeTo.value = '2026-01-01T13:00';
  submit();
  assert.equal(rangeDialog.open, false);
  assert.equal(state.range.end - state.range.start, 3600);
  assert.match(rangeText(state.range), /12:00.*13:00/);
  state.tab = 'Tokens';
  ranges.onclick();
  assert.equal(rangeFrom.value, '2026-01-01T12:00');
  assert.ok(!rangeAll.hidden);
  rangeTo.value = '';
  submit();
  assert.match(rangeText(state.range), /Since/);
  assert.deepEqual(readRange(new URLSearchParams(state.range)), state.range);
  ranges.onclick();
  assert.equal(rangeTo.value, '');
  rangeFrom.value = '';
  rangeTo.value = '2026-01-01T12:00';
  submit();
  assert.match(rangeText(state.range), /ending/);
  assert.deepEqual(readRange(new URLSearchParams(state.range)), state.range);
  rangeAll.onclick();
  assert.deepEqual(state.range, { all: true });
  ranges.onclick();
  presets.onclick({ target: { dataset: {} } });
  assert.equal(rangeDialog.open, true);
  presets.onclick({ target: { dataset: { hours: '168' } } });
  assert.deepEqual(state.range, { hours: 168 });
  const period = { version: '1.2.3', start: 1700000000, end: 1700000900 };
  state.data = { version_periods: [{ version: '2<3', start: period.end, end: null }, period] };
  ranges.onclick();
  assert.equal(controls.periodPicker.hidden, false);
  assert.match(controls.rangePeriod.innerHTML, /2&lt;3.*Now.*1\.2\.3/);
  controls.rangePeriod.value = String(period.start);
  controls.rangePeriod.onchange();
  assert.equal(rangeDialog.open, false);
  assert.deepEqual(state.range, { period: period.start });
  assert.match(rangeText(state.range, state.data), /1\.2\.3/);
  assert.match(rangeText(state.range), /Engine version/);
  ranges.onclick();
  assert.equal(controls.rangePeriod.value, String(period.start));
  assert.ok(rangeTo.value > rangeFrom.value);
  assert.deepEqual(prefetchQueries(state), []);
  controls.rangePeriod.value = String(period.end);
  controls.rangePeriod.onchange();
  ranges.onclick();
  assert.equal(rangeTo.value, '');
  assert.match(rangeText(state.range, state.data), /Now/);
});
