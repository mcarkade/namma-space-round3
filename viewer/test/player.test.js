import test from 'node:test';
import assert from 'node:assert/strict';
import { NavGrid, NOT_WALKABLE } from '../src/nav.js';
import { Player, WALK_SPEED } from '../src/player.js';

function player(paint = () => true) {
  const data = new Int16Array(200 * 200);
  for (let r = 0; r < 200; r++) {
    for (let c = 0; c < 200; c++) {
      if (!paint(c, r)) data[r * 200 + c] = NOT_WALKABLE;
    }
  }
  const nav = new NavGrid({ origin: [0, 0], cell: 0.05, width: 200, depth: 200, layers: 1 }, data);
  return new Player({ nav, eyeHeight: 1.3, spawn: { position: [4, 0, 5], yaw: 0 } });
}

const idle = { fwd: 0, right: 0, fast: false };

test('walking reaches speed promptly and stops within 5 cm on key release', () => {
  const p = player();
  for (let i = 0; i < 9; i++) p.update(1 / 60, { ...idle, fwd: 1 });
  assert.ok(-p.vel.z > 0.9 * WALK_SPEED);
  const z = p.pos.z;
  for (let i = 0; i < 30; i++) p.update(1 / 60, idle);
  assert.ok(z - p.pos.z < 0.05);
  assert.equal(p.vel.z, 0);
  assert.equal(p.eyeY, 1.3, 'flat ground does not bob');
});

test('a diagonal wall keeps its tangent speed at 30, 60 and 144 fps', () => {
  const ends = [];
  for (const fps of [30, 60, 144]) {
    const p = player((c, r) => c + r < 200);
    // Mostly +X, with a small +Z component into the diagonal wall.
    p.yaw = Math.atan2(-1, -0.2);
    let mid;
    for (let i = 0; i < 4 * fps; i++) {
      p.update(1 / fps, { ...idle, fwd: 1 });
      assert.notEqual(p.nav.stand(p.pos.x, p.pos.z, p.pos.y), null);
      if (i === 2 * fps) mid = { ...p.pos };
    }
    assert.ok(p.pos.x - mid.x > 0.8, `stalled at ${fps} fps`);
    assert.ok(p.pos.z < mid.z - 0.8, `lost tangent at ${fps} fps`);
    ends.push(p.pos);
  }
  assert.ok(Math.hypot(ends[0].x - ends[2].x, ends[0].z - ends[2].z) < 0.1);
});

test('stop clears momentum and teleport never accepts a point outside navigation', () => {
  const p = player();
  p.update(0.1, { ...idle, right: 1 });
  p.stop();
  const before = { ...p.pos };
  p.update(0.1, idle);
  assert.deepEqual(p.pos, before);
  assert.equal(p.teleport(-10, 0, -10), false);
  assert.deepEqual(p.pos, before);
});

test('arrow-key turn rotates the view in place; sidestep keys move sideways', () => {
  const p = player();
  for (let i = 0; i < 60; i++) p.update(1 / 60, { ...idle, turn: 1 });
  assert.ok(p.yaw < -1.5 && p.yaw > -2.3, `turned to ${p.yaw}`);
  assert.deepEqual([p.pos.x, p.pos.z], [4, 5], 'turning alone does not move');
  const q = player();
  for (let i = 0; i < 60; i++) q.update(1 / 60, { ...idle, right: 1 });
  assert.ok(q.pos.x - 4 > 1, `sidestep moved ${q.pos.x - 4} m`);
});