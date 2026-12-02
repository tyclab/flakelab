export function previousParentSession(terminal, all) {
  const owner = terminal?.labels?.["flakelab.parent-session"];
  const current = all.find((item) => item.address === terminal?.parent)?.labels?.["flakelab.session"];
  return owner && owner !== current ? owner : null;
}

export function parentKey(terminal, all) {
  const previous = previousParentSession(terminal, all);
  return previous ? `conversation:${previous}` : terminal?.parent;
}
