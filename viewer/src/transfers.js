import { hasArrived } from './path.js';
import { searchPois, validPoi, walkablePin } from './pois.js';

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

export function sceneTransfer(poi, sceneId, goal) {
  const c = poi.connection;
  if (!c || typeof c.scene !== 'string' || !/^[\w-][\w.-]*$/.test(c.scene) || c.scene === sceneId ||
      typeof c.entry !== 'string' || !c.entry.trim() || typeof c.name !== 'string' || !c.name.trim()) return null;
  const params = new URLSearchParams({ scene: c.scene, entry: c.entry });
  const target = goal?.id ?? c.poi;
  if (target != null) {
    if (typeof target !== 'string' || !target.trim() || target === c.entry) return null;
    params.set('poi', target);
  }
  if (c.action != null) {
    if (typeof c.action !== 'string' || !c.action.trim()) return null;
    params.set('door', '1');
    return { doorway: true, name: c.name.trim(), instruction: poi.name, label: c.action.trim(), href: '?' + params, goal };
  }
  return { instruction: `Continue to ${c.name}.`, label: `Open ${c.name}`, href: '?' + params };
}

// A linked place is searched in its own coordinate frame. Only the exit pin belongs on our map.
export function doorDirectory(via, { places, nav, floors, splats }) {
  if (!Array.isArray(places) || new Set(places.map((p) => p?.id)).size !== places.length) return null;
  const candidates = places.filter((p) => validPoi(p) && walkablePin(nav, floors, p));
  const { entry, poi } = via.connection;
  const entrance = candidates.find((p) => p.id === entry);
  if (!entrance || (entrance.entryYaw != null && !Number.isFinite(entrance.entryYaw))) return null;
  const goals = candidates.filter((p) => p.id !== entry && !p.connection);
  const goal = goals.find((p) => p.id === poi);
  if (poi && !goal) return null;
  const [x, y, z] = entrance.position;
  const file = splats?.[splats.length === 1 ? 0 : entrance.floor];
  return { via, goals, floors, from: { x, y, z }, goal, file };
}

export function searchAcrossDoors(local, doors, query) {
  if (!doors.length) return local;
  const linked = doors.flatMap(({ via, goals, floors, from }) =>
    searchPois(goals, query, floors, from).map(({ poi, floor, score }) => ({ poi, floor, score, via })));
  // Prefer local results on equal scores. Comparing distances across scenes would be meaningless.
  return [...local, ...linked].sort((a, b) => a.score - b.score);
}

export function facingDoor(doors, player, floor, places, pending) {
  return doors.find(({ via }) => via.floor === floor &&
    // The entry yaw faces away from this door when arriving in this scene.
    (via === pending || via.entryYaw == null || Math.cos(player.yaw - via.entryYaw) < 0) &&
    hasArrived(player.nav, player.pos, via.position, { floor, places }));
}
