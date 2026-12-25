import { chartGrid, concurrencyCard } from '../ui.js';

const CHARTS = ['decode', 'prefillRate', 'prefill', 'step', 'stepBest', 'tokStep', 'accept', 'running', 'waiting', 'preempted'];
const OVERLAY = ['decode', 'prefillRate', 'waiting'];

export function render(d) {
  const charts = chartGrid(d, CHARTS, OVERLAY);
  return charts ? charts + concurrencyCard(d) : '<p class="empty">No engine samples in this period.</p>';
}
