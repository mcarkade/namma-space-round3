// Which named places to offer when lining the phone up with the model. Pure functions over the walkable grid.

import { MIN_SPAN } from './ar-math.js';

export const POINT_MIN = MIN_SPAN;
export const POINT_MAX = 15;   // m; further away the ring is hard to place on the floor
const POINT_BEST = 6;          // m; far enough for a good turn, near enough to aim at
const VAGUE = new Set(['room', 'zone']); // a room's pin is somewhere inside it, not one spot on the floor
const LEVEL = 1;               // m of height within which two places count as the same floor

export function alignmentPair(a, b) {
  return a.floor === b.floor && Math.abs(a.position[1] - b.position[1]) <= LEVEL &&
    Math.hypot(a.position[0] - b.position[0], a.position[2] - b.position[2]) >= POINT_MIN;
}

// The place you stand to finish a route can be a metre in front of the threshold you can identify.
export function alignmentPlaces(places) {
  const marks = [];
  for (const p of places) {
    const { position, hint } = p.arMark ?? {};
    if (!Array.isArray(position) || position.length !== 3 || !position.every(Number.isFinite) ||
        typeof hint !== 'string' || !hint.trim() || Math.abs(position[1] - p.position[1]) > 0.2 ||
        Math.hypot(position[0] - p.position[0], position[2] - p.position[2]) > 2) continue;
    marks.push({ ...p, position, markHint: hint.trim() });
  }
  const surveyed = new Set(marks.filter((p) => marks.some((q) => alignmentPair(p, q))).map((p) => p.floor));
  return [...marks.filter((p) => surveyed.has(p.floor)), ...places.filter((p) => !surveyed.has(p.floor))];
}

/** True when the straight line between two floor points stays on walkable floor, with no wall or drop between. */
export function inSight(nav, a, b) {
  const dx = b[0] - a[0];
  const dz = b[2] - a[2];
  const n = Math.max(1, Math.ceil(Math.hypot(dx, dz) / (nav.cell / 2)));
  let y = a[1];
  for (let i = 1; i < n; i++) {
    const h = nav.probeCell(nav.col(a[0] + (dx * i) / n), nav.row(a[2] + (dz * i) / n), y);
    if (h === null) return false;
    y = h;
  }
  return Math.abs(y - b[1]) < LEVEL;
}

/** The place nearest a position, preferring places on the same floor. */
export function nearestPlace(places, pos) {
  let best = null;
  let bestD = Infinity;
  for (const p of places) {
    const [x, y, z] = p.position;
    const d = Math.hypot(x - pos[0], z - pos[2]) + (Math.abs(y - pos[1]) < LEVEL ? 0 : 100);
    if (d < bestD) {
      bestD = d;
      best = p;
    }
  }
  return best;
}

/**
 * A second place to mark from `from` (a floor point in the model), on the same floor and at least POINT_MIN away,
 * an exact spot (stairs, door, item) before a room. Best is one in sight to point at, up to POINT_MAX away and
 * nearest POINT_BEST; failing that, the nearest one to walk to. Returns { place, distance, inSight } or null.
 */
export function pointTarget(nav, places, from, exclude = []) {
  let seen = null;
  let walk = null;
  for (const place of places) {
    if (exclude.includes(place)) continue;
    const p = place.position;
    const distance = Math.hypot(p[0] - from[0], p[2] - from[2]);
    if (distance < POINT_MIN || Math.abs(p[1] - from[1]) > LEVEL) continue;
    const vague = VAGUE.has(place.category) ? 3 : 0;
    if (distance <= POINT_MAX && inSight(nav, from, p)) {
      const score = Math.abs(distance - POINT_BEST) + vague;
      if (!seen || score < seen.score) seen = { place, distance, inSight: true, score };
    } else if (!walk || distance + vague < walk.score) {
      walk = { place, distance, inSight: false, score: distance + vague };
    }
  }
  const best = seen ?? walk;
  if (!best) return null;
  const { score, ...out } = best;
  return out;
}
