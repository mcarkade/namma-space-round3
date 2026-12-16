// "Guide me": walks the player along the current route hands-free. It only turns the view and presses
// forward, so the walk goes through the same nav physics (walls, steps, stairs) as a visitor's own.
import { cumulative, hasArrived, pointAt, routeProgress } from './path.js';
import { arrivalLookAt, labelPosition } from './pois.js';

const AHEAD = 1.2;               // m along the route the walker heads for
const TURN_RATE = 2.2;           // rad/s, the fastest the view turns
const STOP_TURN = Math.PI / 3;   // heading error at which the walker stops and turns on the spot
const PITCH_RATE = 3;            // 1/s, how quickly the view levels or tips toward the stairs
const END = 0.3;                 // m from the route's end: nothing left to walk

const wrap = (a) => Math.atan2(Math.sin(a), Math.cos(a));

function faceDestination(dt, player, destination) {
  if (!destination) return null;
  const target = arrivalLookAt(destination) ?? labelPosition(destination);
  if (!target) return null;
  const [x, y, z] = target;
  const dx = x - player.pos.x, dz = z - player.pos.z;
  const distance = Math.hypot(dx, dz);
  if (distance < 0.15) return null;
  const yaw = wrap(Math.atan2(-dx, -dz) - player.yaw);
  const pitch = Math.max(-0.6, Math.min(0.6, Math.atan2(y - player.eyeY, distance))) - player.pitch;
  if (Math.abs(yaw) < 0.015 && Math.abs(pitch) < 0.025) return null;
  const step = Math.max(0, Math.min(dt, 0.1));
  player.yaw += Math.sign(yaw) * Math.min(TURN_RATE * step, Math.abs(yaw) * (1 - Math.exp(-9 * step)));
  player.pitch += pitch * (1 - Math.exp(-6 * step));
  return { fwd: 0, right: 0, turn: 0, fast: false };
}

/** True when the body walks straight from the feet to `p` without being stopped or turned aside by a wall. */
function reaches(player, [x, , z]) {
  const { pos, nav } = player;
  const m = nav.move(pos.x, pos.y, pos.z, x - pos.x, z - pos.z);
  return Math.hypot(m.x - x, m.z - z) < 0.03;
}

export class Guide {
  constructor() {
    this.route = null;
    this.along = null;
  }

  /**
   * Turn the player toward the route ahead and return this frame's movement axes, or null once the end is
   * reached (or there is no route to follow).
   */
  steer(dt, player, route, places = [], destination = null) {
    if (!route || route.points.length < 2) return null;
    if (route !== this.route) {
      this.route = route;
      this.along = cumulative(route.points);
    }
    const { pos } = player;
    const end = this.along.at(-1);
    const { along } = routeProgress(route.points, pos);
    // Head for the furthest point within AHEAD that a straight walk reaches; further on, it may be round a corner.
    let ahead = Math.min(along + AHEAD, end);
    let target = pointAt(route.points, ahead, this.along);
    while (ahead > along + 0.15 && !reaches(player, target)) {
      ahead -= 0.1;
      target = pointAt(route.points, ahead, this.along);
    }
    const [tx, ty, tz] = target;
    const dx = tx - pos.x, dz = tz - pos.z, flat = Math.hypot(dx, dz);
    if (end - along < END && flat < END) {
      if (!route.exact) return null;
      if (hasArrived(player.nav, pos, route.points.at(-1), { floor: route.floors.at(-1), places })) {
        return faceDestination(dt, player, destination);
      }
    }
    // Yaw 0 looks toward -Z, so forward is (-sin yaw, -cos yaw).
    const error = wrap(Math.atan2(-dx, -dz) - player.yaw);
    player.yaw += Math.sign(error) * Math.min(Math.abs(error), TURN_RATE * dt);
    // Level on a floor, tipped along the stairs, a little down to see the floor ahead.
    const pitch = 0.6 * Math.atan2(ty - pos.y, Math.max(flat, 0.3)) - 0.06;
    player.pitch += (pitch - player.pitch) * (1 - Math.exp(-PITCH_RATE * dt));
    const left = Math.abs(wrap(Math.atan2(-dx, -dz) - player.yaw));
    const fwd = left >= STOP_TURN ? 0 : Math.cos(left * (Math.PI / 2) / STOP_TURN);
    return { fwd, right: 0, turn: 0, fast: false };
  }
}
