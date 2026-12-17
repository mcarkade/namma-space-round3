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
export function doorDirectory(via, { places, nav, floors, splats, surfaces = [] }) {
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
  return { via, goals, nav, floors, from: { x, y, z }, goal, file, entrance, surfaces };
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

const WALL = 0.15; // m between the two photographed faces of a door

/**
 * Where the area behind a door lies on this area's map: the rigid motion that puts the far side's
 * door photo plane against ours, facing it, one wall thickness apart. Each door's plane is the
 * surface photographed for its pin (`<pin id>-plane`); the pin stands on that area's side.
 * Returns {cos, sin, tx, tz}, mapping far (x, z) to here as (cos x - sin z + tx, sin x + cos z + tz),
 * or null when either plane is missing.
 */
export function doorLink(hereSurfaces, herePin, farSurfaces, farPin) {
  const face = (surfaces, pin) => {
    const s = surfaces?.find((f) => typeof f?.texture === 'string' && f.texture.startsWith(`${pin.id}-plane`));
    const xs = s?.corners?.map((c) => c[0]), zs = s?.corners?.map((c) => c[2]);
    if (!xs?.length || ![...xs, ...zs].every(Number.isFinite)) return null;
    const cx = (Math.min(...xs) + Math.max(...xs)) / 2, cz = (Math.min(...zs) + Math.max(...zs)) / 2;
    const [a, b] = [s.corners[0], s.corners.find((c) => Math.hypot(c[0] - s.corners[0][0], c[2] - s.corners[0][2]) > 0.1)];
    if (!b) return null;
    let nx = -(b[2] - a[2]), nz = b[0] - a[0];
    const k = Math.hypot(nx, nz);
    nx /= k; nz /= k;
    if (nx * (pin.position[0] - cx) + nz * (pin.position[2] - cz) < 0) { nx = -nx; nz = -nz; } // toward the pin's side
    return { cx, cz, nx, nz };
  };
  const here = face(hereSurfaces, herePin), far = face(farSurfaces, farPin);
  if (!here || !far) return null;
  // The far side's inward normal turns to point away from our side.
  const angle = Math.atan2(-here.nz, -here.nx) - Math.atan2(far.nz, far.nx);
  const cos = Math.round(Math.cos(angle) * 1e9) / 1e9, sin = Math.round(Math.sin(angle) * 1e9) / 1e9;
  return {
    cos, sin,
    tx: here.cx - here.nx * WALL - (cos * far.cx - sin * far.cz),
    tz: here.cz - here.nz * WALL - (sin * far.cx + cos * far.cz),
  };
}

/** The same link seen from the far side. */
export function invertLink({ cos, sin, tx, tz }) {
  return { cos, sin: -sin, tx: -(cos * tx + sin * tz), tz: sin * tx - cos * tz };
}

export function applyLink(l, x, z) {
  return [l.cos * x - l.sin * z + l.tx, l.sin * x + l.cos * z + l.tz];
}
