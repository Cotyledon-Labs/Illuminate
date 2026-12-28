// Minimal stand-ins for the DOM and canvas so view code runs under node --test.

export class FakeContext {
  constructor() { this.calls = []; }
  measureText(text) { return { width: 6 * text.length }; }
}
for (const name of ['clearRect', 'beginPath', 'moveTo', 'lineTo', 'stroke', 'fill', 'closePath', 'fillText', 'fillRect', 'setLineDash']) {
  FakeContext.prototype[name] = function (...args) { this.calls.push([name, ...args]); };
}

export function count(ctx, name) {
  return ctx.calls.filter((c) => c[0] === name).length;
}

// Element with value/dataset/handlers; querySelector(All) resolve from a lookup table.
export class FakeElement {
  constructor(props = {}) {
    Object.assign(this, { value: '', dataset: {}, textContent: '', className: '', innerHTML: '' }, props);
    this.children = {};
    this.lists = {};
  }
  querySelector(selector) { return this.children[selector] ?? null; }
  querySelectorAll(selector) { return this.lists[selector] ?? []; }
}
