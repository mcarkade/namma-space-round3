// A lift or an unfilmed passage separates two walks. Only the operator can confirm that link.
export function liftPairs(places, from, to) {
  if (from === null || to == null || from === to) return [];
  const stops = new Map();
  for (const p of places) {
    if (!p.position || typeof p.lift !== 'string' || !p.lift.trim()) continue;
    const id = p.lift.trim();
    if (!stops.has(id)) stops.set(id, new Map());
    const floors = stops.get(id);
    // More than one entrance for this lift on the same floor is ambiguous.
    floors.set(p.floor, floors.has(p.floor) ? null : p);
  }
  return [...stops.values()].filter((m) => m.get(from) && m.get(to))
    .map((m) => ({ entry: m.get(from), exit: m.get(to) }));
}

export function onFloor(route, floor) {
  return route.exact && route.floors.length === 1 && route.floors[0] === floor;
}

export function sceneTransfer(poi, sceneId) {
  const c = poi.connection;
  if (!c || typeof c.scene !== 'string' || !/^[\w-][\w.-]*$/.test(c.scene) || c.scene === sceneId ||
      typeof c.entry !== 'string' || !c.entry.trim() || typeof c.name !== 'string' || !c.name.trim()) return null;
  const params = new URLSearchParams({ scene: c.scene, entry: c.entry });
  if (typeof c.poi === 'string' && c.poi) params.set('poi', c.poi);
  return { instruction: `Continue to ${c.name}.`, label: `Open ${c.name}`, href: '?' + params };
}
