/** Geometry along a walking route: a polyline of [x, y, z] floor points from the router. */
import { FLOOR_TOLERANCE } from './ar-math.js';

const ARRIVAL_LEVEL_TOLERANCE = 0.08; // Allow floor noise, but stop on the landing, not one tread early.

function reaches(nav, pos, [x, y, z]) {
  const step = nav.move(pos.x, pos.y, pos.z, x - pos.x, z - pos.z);
  return step.y === y && Math.hypot(step.x - x, step.z - z) < 0.05;
}

/** A wall can separate the phone from the standing spot chosen for routing. Check both sides. */
export function canWalkLastStep(nav, pos, end, { radius = 1, measured } = {}) {
  const [x, y, z] = end;
  if (Math.hypot(pos.x - x, pos.y - y, pos.z - z) > radius || !reaches(nav, pos, end)) return false;
  if (!measured) return true;
  const foot = measured.y ?? pos.y;
  if (Math.abs(foot - pos.y) > FLOOR_TOLERANCE) return false;
  if (measured.x === pos.x && measured.z === pos.z) return true;
  const ground = nav.probeCell(nav.col(measured.x), nav.row(measured.z), foot, FLOOR_TOLERANCE, FLOOR_TOLERANCE);
  return ground !== null && reaches(nav, { ...measured, y: ground }, end);
}

/** A viewpoint and a walking arrival must agree on which side of the corridor the visitor is on. */
export function closestToPlace(at, [x, , z], floor, places, margin = 0) {
  const limit = Math.hypot(at.x - x, at.z - z) - margin + 1e-8;
  for (const place of places) {
    if (place.floor !== floor) continue;
    const [px, , pz] = place.position;
    if (px === x && pz === z) continue;
    if (Math.hypot(at.x - px, at.z - pz) <= limit) return false;
  }
  return true;
}

/** Compare the measured position before AR snaps it to a path. */
export function hasArrived(nav, pos, end, { floor, places = [], measured, wasHere = false } = {}) {
  const margin = wasHere ? 0.12 : 0; // Keep an AR arrival through small tracking fluctuations.
  const [x, y, z] = end;
  const at = measured ?? pos;
  const distance = Math.hypot(at.x - x, at.z - z);
  const dy = (at.y ?? pos.y) - y;
  if (Math.abs(pos.y - y) > ARRIVAL_LEVEL_TOLERANCE) return false;
  if (measured && Math.abs(dy) > FLOOR_TOLERANCE) return false;
  if (Math.hypot(distance, dy) > 1 + margin || !canWalkLastStep(nav, pos, end, { radius: 1 + margin, measured })) return false;
  return closestToPlace(at, end, floor, places, margin);
}

/** Where `pos` is along the route: squared distance to it, metres from the start, and the segment index. */
export function routeProgress(points, pos) {
  if (points.length === 1) {
    const [x, y, z] = points[0];
    return { nearest2: (pos.x - x) ** 2 + (pos.y - y) ** 2 + (pos.z - z) ** 2, along: 0, index: 0 };
  }
  let nearest2 = Infinity, along = 0, travelled = 0, index = 0;
  for (let i = 1; i < points.length; i++) {
    const [x, y, z] = points[i - 1], [tx, ty, tz] = points[i];
    const vx = tx - x, vy = ty - y, vz = tz - z;
    const dx = pos.x - x, dy = pos.y - y, dz = pos.z - z;
    const length2 = vx * vx + vy * vy + vz * vz;
    if (!length2) continue;
    const t = Math.max(0, Math.min(1, (vx * dx + vy * dy + vz * dz) / length2));
    const d2 = (dx - t * vx) ** 2 + (dy - t * vy) ** 2 + (dz - t * vz) ** 2;
    const length = Math.sqrt(length2);
    if (d2 < nearest2) {
      nearest2 = d2;
      along = travelled + t * length;
      index = i - 1;
    }
    travelled += length;
  }
  return { nearest2, along, index };
}

/** Distance from the start to each point, measured along the route. */
export function cumulative(points) {
  const out = [0];
  for (let i = 1; i < points.length; i++) {
    const [x, y, z] = points[i - 1], [tx, ty, tz] = points[i];
    out.push(out[i - 1] + Math.hypot(tx - x, ty - y, tz - z));
  }
  return out;
}

/** The point `s` metres along the route (clamped to its ends). */
export function pointAt(points, s, along = cumulative(points)) {
  if (s <= 0 || points.length === 1) return points[0].slice();
  for (let i = 1; i < points.length; i++) {
    if (along[i] < s) continue;
    const span = along[i] - along[i - 1];
    const t = span > 0 ? (s - along[i - 1]) / span : 0;
    return points[i - 1].map((v, k) => v + (points[i][k] - v) * t);
  }
  return points.at(-1).slice();
}

const TURN = 35 * Math.PI / 180; // a bend sharper than this is announced as a turn
const SHORT = 0.25;              // m; shorter level pieces (stair nosings, grid steps) don't set a heading
const DOOR_TURN = Math.PI / 3;   // ignore the shallow diagonal joining a door to the corridor

/**
 * The next announcement from `s` metres along the route, within `range` metres:
 * { kind: 'left' | 'right', in } at a bend, { kind: 'floor', to, in } at the start of the stairs,
 * else { kind: 'straight', in: metres to the end or to the range }. `floorOf(y)` returns a floor index or
 * null on the stairs. Headings are taken in plan (x, z); +Y is up, so a positive cross product is a left turn.
 */
export function nextCue(points, s, floorOf, range = 25, along = cumulative(points)) {
  const end = along.at(-1);
  const here = floorOf(pointAt(points, s, along)[1]);
  let heading = null, stairEntry = null;
  for (let i = 1; i < points.length; i++) {
    if (along[i] <= s) continue;
    if (along[i - 1] - s > range) break;
    const [x, y, z] = points[i - 1], [tx, ty, tz] = points[i];
    const at = Math.max(0, along[i - 1] - s);
    const floor = floorOf(ty);
    if (here !== null) {
      // On approach, announce the first step before any turns on a half-landing.
      if (floor === null) {
        stairEntry ??= at;
        continue;
      }
      if (floor !== here) return { kind: 'floor', to: floor, in: stairEntry ?? at };
      stairEntry = null;
    }
    const dx = tx - x, dz = tz - z, flat = Math.hypot(dx, dz);
    if (flat < SHORT || Math.abs(ty - y) > 0.5 * flat) continue; // stair runs keep the heading of their approach
    const h = [dx / flat, dz / flat];
    if (heading) {
      const cross = heading[1] * h[0] - heading[0] * h[1];
      const dot = heading[0] * h[0] + heading[1] * h[1];
      const nearEndpoint = Math.min(along[i - 1], end - along[i - 1]) < 1;
      if (Math.atan2(Math.abs(cross), dot) > (nearEndpoint ? DOOR_TURN : TURN)) {
        return { kind: cross > 0 ? 'left' : 'right', in: at };
      }
    }
    heading = h;
  }
  return { kind: 'straight', in: Math.max(0, Math.min(end - s, range)) };
}
