import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { NavGrid, nearestFloorIndex } from '../src/nav.js';
import { Router } from '../src/route.js';
import { Player } from '../src/player.js';
import { Guide } from '../src/guide.js';
import { Wayfinding } from '../src/wayfinding.js';

const fixture = new URL('../public/scenes/test-house/', import.meta.url);
const read = (name) => readFileSync(new URL(name, fixture));
const manifest = JSON.parse(read('manifest.json'));
const bin = read('nav.bin');
const nav = new NavGrid(manifest.nav, new Int16Array(bin.buffer, bin.byteOffset, bin.length / 2));
const floors = manifest.floors;
const pois = JSON.parse(read('pois.json')).filter((p) => p.position);
const byId = (id) => pois.find((p) => p.id === id);

test('Go there stands on a marked viewpoint and looks across the room', () => {
  const player = new Player({ nav, eyeHeight: manifest.eyeHeight, spawn: manifest.spawn });
  const poi = byId('pillar');
  const [x, y, z] = poi.position;
  const target = { ...poi, arrivalLookAt: [x - 4, y + 1, z - 3] };
  const view = { player, nav, floors, placed: pois, minimap: { currentLevel: () => poi.floor }, clear() {} };
  assert.ok(Wayfinding.prototype.jump.call(view, target));
  assert.deepEqual(player.pos, { x, y, z });
  assert.equal(player.yaw, Math.atan2(4, 3));
  assert.ok(Math.abs(player.pitch - Math.atan2(y + 1 - player.eyeY, 5)) < 1e-8);
});

/** Let the guide walk from the spawn to a place at 60 fps; returns where it stopped and how long it took. */
function guideTo(id, { yaw = manifest.spawn.yaw ?? 0, view } = {}) {
  const player = new Player({ nav, eyeHeight: manifest.eyeHeight, spawn: { ...manifest.spawn, yaw } });
  const target = byId(id).position;
  const route = new Router(nav, floors).find([player.pos.x, player.pos.y, player.pos.z], target);
  const guide = new Guide();
  const dt = 1 / 60;
  let t = 0;
  let stuck = 0;
  while (t < 180) {
    const axes = guide.steer(dt, player, route, [], view);
    if (!axes) break;
    const before = { ...player.pos };
    player.update(dt, axes);
    stuck = Math.hypot(player.pos.x - before.x, player.pos.z - before.z) < 1e-4 && axes.fwd > 0.5 ? stuck + dt : 0;
    assert.ok(stuck < 1.5, `the guided walker got stuck at ${JSON.stringify(player.pos)}`);
    t += dt;
  }
  return { player, route, seconds: t, end: route.points.at(-1) };
}

test('Guide me walks from the entrance up the stairs to a room on the next floor', () => {
  const { player, route, seconds, end } = guideTo('reading-room');
  assert.ok(route.points.length > 2);
  assert.ok(Math.hypot(player.pos.x - end[0], player.pos.z - end[2]) < 0.5, `stopped ${JSON.stringify(player.pos)}, end ${end}`);
  assert.equal(nearestFloorIndex(floors, player.pos.y), 1);
  // Near walking pace: no long turns on the spot or wall sliding.
  assert.ok(seconds < (route.length / 1.3) * 1.6 + 3, `${seconds.toFixed(1)} s for ${route.length.toFixed(1)} m`);
});

test('Guide me turns round first when the route starts behind the walker', () => {
  const ahead = guideTo('pillar');
  const behind = guideTo('pillar', { yaw: (manifest.spawn.yaw ?? 0) + Math.PI });
  for (const run of [ahead, behind]) {
    assert.ok(Math.hypot(run.player.pos.x - run.end[0], run.player.pos.z - run.end[2]) < 0.5);
  }
  assert.ok(behind.seconds < ahead.seconds + 3, `${behind.seconds.toFixed(1)} s vs ${ahead.seconds.toFixed(1)} s`);
});

test('the guide finishes at the walkable stop and faces the feature or its chosen view', () => {
  const position = byId('pillar').position;
  const [x, y, z] = position;
  const labelPosition = [x + 1, y + 1.4, z];
  for (const arrivalLookAt of [undefined, [x - 4, y + 2, z - 3]]) {
    const view = { position, labelPosition, arrivalLookAt };
    const { player, seconds } = guideTo('pillar', { view });
    const [tx, , tz] = arrivalLookAt ?? labelPosition;
    const angle = Math.atan2(player.pos.x - tx, player.pos.z - tz);
    assert.ok(Math.cos(angle - player.yaw) > 0.999);
    assert.ok(Math.hypot(player.pos.x - x, player.pos.z - z) < 0.31);
    assert.ok(seconds < 30);
  }
});
