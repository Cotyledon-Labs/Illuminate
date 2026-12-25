// Event streams only while the tab shows. A browser allows six connections to one host, and each open dashboard
// would hold two, so a fourth tab could not load.

// `open()` opens the streams and returns the function that closes them.
export function whileVisible(doc, open) {
  let close = null;
  const stop = () => { close?.(); close = null; };
  const update = () => {
    if (doc.visibilityState === 'hidden') stop();
    else close ??= open();
  };
  doc.addEventListener('visibilitychange', update);
  update();
  return { restart: () => { stop(); update(); } };
}
