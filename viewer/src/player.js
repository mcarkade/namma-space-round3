// First-person body: look angles, smoothed velocity, nav-constrained movement.
export const WALK_SPEED = 1.3; // m/s
export const FAST_SPEED = 2.6; // m/s
const ACCEL = 18; // 1/s: velocity chases its target with this rate (exponential, frame-rate independent)
const DECEL = 24;
const EYE_OMEGA = 9; // 1/s: critically damped eye-height spring
const PITCH_LIMIT = (85 * Math.PI) / 180;
const MAX_DT = 0.1;
const TURN_RATE = 1.9; // rad/s for the arrow keys

export class Player {
  constructor({ nav, eyeHeight, spawn }) {
    this.nav = nav;
    this.eyeHeight = eyeHeight;
    this.pos = { x: 0, y: 0, z: 0 }; // feet
    this.vel = { x: 0, z: 0 };
    this.yaw = spawn.yaw ?? 0; // radians about +Y, 0 looks toward -Z
    this.pitch = 0;
    this.eyeY = 0;
    this.eyeVel = 0;
    if (!nav || !this.teleport(...spawn.position)) throw new Error('No walkable spawn in this scene');
  }

  /** Put the feet at a point. With nav, snaps to the nearest surface that fits the body. */
  teleport(x, y, z) {
    const p = this.nav.place(x, z, y, 0.4);
    if (!p) return false;
    this.pos = p;
    this.stop();
    this.eyeY = p.y + this.eyeHeight;
    this.eyeVel = 0;
    return true;
  }

  stop() {
    this.vel.x = this.vel.z = 0;
  }

  look(dx, dy, sensitivity) {
    this.yaw -= dx * sensitivity;
    this.pitch -= dy * sensitivity;
    this.pitch = Math.max(-PITCH_LIMIT, Math.min(PITCH_LIMIT, this.pitch));
  }

  /**
   * @param {number} dt seconds
   * @param {{fwd:number, right:number, fast:boolean}} input axes in [-1, 1]
   */
  update(dt, input) {
    dt = Math.min(dt, MAX_DT);
    if (!(dt > 0)) return;
    this.yaw -= (input.turn ?? 0) * TURN_RATE * dt;

    const speed = input.fast ? FAST_SPEED : WALK_SPEED;
    const sinY = Math.sin(this.yaw);
    const cosY = Math.cos(this.yaw);
    // Forward and strafe stay on the ground regardless of view pitch.
    let wx = -sinY * input.fwd + cosY * input.right;
    let wz = -cosY * input.fwd - sinY * input.right;
    const len = Math.hypot(wx, wz);
    if (len > 1) {
      wx /= len;
      wz /= len;
    }
    const moving = len > 1e-3;
    const k = 1 - Math.exp(-(moving ? ACCEL : DECEL) * dt);
    this.vel.x += (wx * speed - this.vel.x) * k;
    this.vel.z += (wz * speed - this.vel.z) * k;
    if (!moving && Math.hypot(this.vel.x, this.vel.z) < 0.01) this.stop();

    const m = this.nav.move(this.pos.x, this.pos.y, this.pos.z, this.vel.x * dt, this.vel.z * dt);
    this.pos = { x: m.x, y: m.y, z: m.z };
    // Keep the intended velocity. Clearing world axes on contact also kills
    // the tangent on diagonal walls and makes each frame accelerate from rest.

    // Critically damped spring toward the eye height: smooth over stair treads and landings.
    const target = this.pos.y + this.eyeHeight;
    const x = this.eyeY - target;
    const e = Math.exp(-EYE_OMEGA * dt);
    const t = this.eyeVel + EYE_OMEGA * x;
    this.eyeY = target + (x + t * dt) * e;
    this.eyeVel = (this.eyeVel - EYE_OMEGA * t * dt) * e;
  }

  applyTo(camera) {
    camera.position.set(this.pos.x, this.eyeY, this.pos.z);
    camera.rotation.set(this.pitch, this.yaw, 0, 'YXZ');
  }
}
