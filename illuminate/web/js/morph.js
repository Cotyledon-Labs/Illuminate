// Update a drawn node to match a freshly built one, writing only what differs. An element that stays keeps its scroll
// position, focus, hover, text selection and handlers. A replaced one loses them, and paints as new content.

// The name of an element among its siblings. Only elements with the same name (or both without one) are the same.
const nameOf = (node) => (node.nodeType === 1 ? node.getAttribute('id') ?? node.getAttribute('data-id') ?? node.getAttribute('data-key') : null);
const same = (a, b) => a.nodeName === b.nodeName && nameOf(a) === nameOf(b);

const FIELDS = ['INPUT', 'SELECT', 'TEXTAREA'];

// Whether the user is in this field, or in a part that works as one field (data-hold).
function inUse(node) {
  const active = node.ownerDocument?.activeElement;
  if (!active) return false;
  return node === active ? FIELDS.includes(node.nodeName) : node.hasAttribute('data-hold') && node.contains(active);
}

function morphAttributes(node, fresh) {
  // `open` is the user's choice on a <details>, not part of the data. Drawing sets a canvas's size.
  for (const { name } of Array.from(node.attributes)) {
    if (name !== 'open' && node.nodeName !== 'CANVAS' && !fresh.hasAttribute(name)) node.removeAttribute(name);
  }
  for (const { name, value } of Array.from(fresh.attributes)) {
    if (node.getAttribute(name) === value) continue;
    node.setAttribute(name, value);
    // Once the user has used a field, its attributes no longer set what it shows.
    if (name === 'value' && node.nodeName === 'INPUT' && node.value !== value) node.value = value;
    if (name === 'selected') node.selected = true;
  }
}

function morphChildren(node, fresh) {
  const wanted = Array.from(fresh.childNodes); // moving a child out of `fresh` changes its live list
  wanted.forEach((child, i) => {
    const current = node.childNodes[i];
    if (!current) {
      node.append(child);
      return;
    }
    if (!same(current, child)) {
      const rest = Array.from(node.childNodes).slice(i);
      const found = nameOf(child) == null ? -1 : rest.findIndex((n) => same(n, child));
      if (found > 0) rest.slice(0, found).forEach((n) => n.remove());
      else if (nameOf(current) != null && wanted.slice(i).some((n) => same(n, current))) {
        node.insertBefore(child, current);
        return;
      }
    }
    morph(node.childNodes[i], child);
  });
  while (node.childNodes.length > wanted.length) node.childNodes[node.childNodes.length - 1].remove();
}

export function morph(node, fresh) {
  if (!same(node, fresh)) {
    node.replaceWith(fresh);
    return;
  }
  if (node.nodeType !== 1) {
    if (node.nodeValue !== fresh.nodeValue) node.nodeValue = fresh.nodeValue;
    return;
  }
  if (node.hasAttribute('data-live')) return; // scripts fill it, so its markup says nothing about what it shows
  if (inUse(node)) return; // a later update brings it up to date
  if (node.nodeName === 'svg') { // a plot can hold thousands of dots, with no state to keep
    if (!node.isEqualNode(fresh)) node.replaceWith(fresh);
    return;
  }
  morphAttributes(node, fresh);
  morphChildren(node, fresh);
}
