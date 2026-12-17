import test from 'node:test';
import assert from 'node:assert/strict';
import { Object3D } from 'three';
import { ArNavigation } from '../src/ar.js';
import { Guide } from '../src/guide.js';
import { NavGrid, NOT_WALKABLE } from '../src/nav.js';
import { canWalkLastStep, cumulative, hasArrived } from '../src/path.js';
import { Player } from '../src/player.js';
import { Router } from '../src/route.js';
import { Wayfinding } from '../src/wayfinding.js';

const floors = [{ name: 'First floor', y: 0 }, { name: 'Second floor', y: 3 }];
function twoFloors() {
  const grid = { origin: [0, 0], width: 60, depth: 40, layers: 2, cell: 0.1 };
  const cells = grid.width * grid.depth;
  return new NavGrid(grid, new Int16Array(2 * cells).fill(3000, cells));
}
const nav = twoFloors();
const router = new Router(nav, floors);
const door = { name: 'Room 168', floor: 0, position: [2, 0, 2] };
const opposite = { name: 'Room 169', floor: 0, position: [2, 0, 1.4] };
const above = { name: 'Room 269', floor: 1, position: [2, 3, 1.8] };
const places = [door, opposite, above];

test('Go there cannot start inside the opposite entrance’s arrival area', () => {
  const player = new Player({ nav, eyeHeight: 1.4, spawn: { position: opposite.position, yaw: 0 } });
  const way = { player, nav, floors, placed: places, minimap: { currentLevel: () => 0 }, clear() {} };
  for (const [target, other] of [[door, opposite], [opposite, door]]) {
    assert.ok(Wayfinding.prototype.jump.call(way, target));
    assert.equal(hasArrived(nav, player.pos, target.position, { floor: 0, places }), true);
    assert.equal(hasArrived(nav, player.pos, other.position, { floor: 0, places }), false);
  }
});

test('arrival requires the intended side of the corridor and ignores places on other floors', () => {
  const at = (z) => hasArrived(nav, { x: 2, y: 0, z }, door.position, { floor: 0, places });
  assert.equal(at(1.4), false);
  assert.equal(at(1.7), false);
  assert.equal(at(1.8), true);
  const snapped = { x: 2, y: 0, z: 1.8 };
  assert.equal(hasArrived(nav, snapped, door.position, { floor: 0, places, measured: { x: 2, z: 1.4 } }), false);
  assert.equal(hasArrived(nav, snapped, door.position, { floor: 0, places, measured: { x: 2, z: 3.1 } }), false);
});

test('Guide me keeps moving to the requested pin even when two places are only 25 cm apart', () => {
  const other = { floor: 0, position: [2, 0, 1.75] };
  const route = router.find(other.position, door.position);
  const player = new Player({ nav, eyeHeight: 1.4, spawn: { position: other.position, yaw: 0 } });
  const guide = new Guide();
  for (let i = 0; i < 180; i++) {
    const axes = guide.steer(1 / 30, player, route, [other, door]);
    if (!axes) break;
    player.update(1 / 30, axes);
  }
  assert.ok(player.pos.z > 1.875 && player.pos.z <= 2.05, JSON.stringify(player.pos));
});

function simulateAr(t, grid, start, destination, pins) {
  const elements = {};
  globalThis.document = { getElementById: (id) => elements[id] ??= {} };
  t.after(() => { delete globalThis.document; });
  const route = new Router(grid, floors).find(start, destination.position);
  const ar = Object.assign(Object.create(ArNavigation.prototype), {
    nav: grid, floors, route, places: pins, along: cumulative(route.points), destination,
    way: { floorName: (i) => floors[i].name, placed: pins },
    phase: 'guide', checkFloor: 0, T: { yaw: 0, t: [0, 0, 0] }, heights: [1.4],
    marks: [], routeGroup: new Object3D(), checkButton: {}, overlay: { classList: { toggle() {} } }, reticle: new Object3D(), renderer: { render() {} },
    chevrons: Array.from({ length: 10 }, () => new Object3D()),
    plan() { assert.fail('following a short route should not trigger replanning'); },
  });
  t.after(() => clearTimeout(ar.flashTimer));
  const stand = (z) => {
    ar.viewer = [start[0], 1.4, z];
    ar.guide(2000);
    return elements['ar-detail'].textContent;
  };
  return { ar, stand, elements };
}

test('AR shows a final arrow from the opposite door, holds through jitter and resumes on departure', (t) => {
  const { ar, stand } = simulateAr(t, nav, opposite.position, door, places);
  assert.doesNotMatch(stand(1.4), /arrived/);
  assert.ok(ar.chevrons.some((arrow) => arrow.visible));
  assert.match(stand(1.8), /arrived/);
  assert.match(stand(1.68), /arrived/);
  assert.doesNotMatch(stand(1.4), /arrived/);
});

test('AR follows a bend in the last 80 cm instead of pointing through the obstacle', (t) => {
  const grid = twoFloors();
  grid.data[20 * grid.width + 20] = NOT_WALKABLE;
  const target = { ...door, position: [2, 0, 2.3] };
  const { ar, stand } = simulateAr(t, grid, [2, 0, 1.8], target, [target]);
  assert.doesNotMatch(stand(1.8), /arrived/);
  assert.ok(ar.chevrons[0].visible && ar.chevrons[0].position.x < 1.9);
  assert.match(stand(2.3), /arrived/);
});

test('AR cannot finish through a barrier even when the nearest standing spot is on the destination side', (t) => {
  const grid = new NavGrid({ origin: [0, 0], width: 80, depth: 80, layers: 1, cell: 0.05 }, new Int16Array(6400));
  for (let row = 0; row < grid.depth; row++) {
    for (const col of [35, 40]) grid.data[row * grid.width + col] = NOT_WALKABLE;
  }
  const target = { ...door, position: [2.3, 0, 2] };
  const measured = { x: 1.95, y: 0, z: 2 };
  const snapped = grid.place(measured.x, measured.z, measured.y, 1, 0.6);
  assert.equal(snapped.x, 2.2);
  assert.equal(canWalkLastStep(grid, measured, target.position), false);
  assert.equal(canWalkLastStep(grid, snapped, target.position), true);
  assert.equal(hasArrived(grid, snapped, target.position, { floor: 0, places: [target], measured }), false);
  const { ar, elements } = simulateAr(t, grid, [2.2, 0, 2], target, [target]);
  ar.viewer = [1.95, 1.4, 2];
  ar.guide(2000);
  assert.match(elements['ar-detail'].textContent, /realign/i);
  assert.ok(!ar.chevrons.some(c => c.visible));
  ar.viewer = [2.13, 1.4, 2]; // slight nudge, same side of the wall
  ar.guide(2100);
  assert.match(elements['ar-detail'].textContent, /arrived/);
});

test('AR tolerates hand movement but not a 55 cm vertical snap at the destination', (t) => {
  const { ar, elements } = simulateAr(t, nav, opposite.position, door, places);
  ar.viewer = [2, 1.4 + 0.55, 2];
  ar.guide(2000);
  assert.doesNotMatch(elements['ar-detail'].textContent, /arrived/);
  assert.ok(!ar.chevrons.some(c => c.visible));
  ar.viewer = [2, 1.4 + 0.3, 2];
  ar.guide(2100);
  assert.match(elements['ar-detail'].textContent, /arrived/);
});

test('a reachable landing still requires stepping off the last tread', () => {
  const grid = twoFloors();
  grid.data.fill(125, 0, 17 * grid.width);
  const step = { x: 2, y: 0.125, z: 1.45 };
  const measured = { ...step, y: 0.03 };
  assert.ok(canWalkLastStep(grid, step, door.position));
  assert.equal(hasArrived(grid, step, door.position), false);
  assert.equal(hasArrived(grid, step, door.position, { measured }), false);
  const landing = { x: 2, y: 0, z: 1.88 };
  assert.ok(hasArrived(grid, landing, door.position, { measured: { ...landing, y: 0.13 } }));
});

test('AR rejects arrival 45 cm up the stairs even when the phone is held low', () => {
  const grid = twoFloors();
  grid.data.fill(450, 0, 17 * grid.width);
  grid.data.fill(225, 17 * grid.width, 18 * grid.width);
  const measured = { x: 2, y: 0.25, z: 1.62 };
  const step = grid.place(measured.x, measured.z, measured.y, 1, 0.6);
  assert.equal(step.y, 0.45);
  assert.equal(canWalkLastStep(grid, step, door.position), true);
  assert.equal(hasArrived(grid, step, door.position, { floor: 0, measured }), false);
});

test('AR hides directions on lost or emulated tracking and resumes on a fresh pose', (t) => {
  const { ar, elements, stand } = simulateAr(t, nav, opposite.position, door, places);
  stand(1.4);
  const pose = { transform: { position: { x: 2, y: 1.4, z: 2 } } };
  for (const lost of [null, { ...pose, emulatedPosition: true }]) {
    ar.frame(1000, { getViewerPose: () => lost });
    assert.equal(elements['ar-lost'].hidden, false);
    assert.equal(ar.routeGroup.visible, false);
    assert.equal(elements['ar-route'].hidden, true);
  }
  ar.frame(1100, { getViewerPose: () => ({ ...pose, emulatedPosition: false }) });
  assert.equal(elements['ar-lost'].hidden, true);
  assert.equal(ar.routeGroup.visible, true);
  assert.equal(elements['ar-route'].hidden, false);
  assert.match(elements['ar-detail'].textContent, /arrived/);
});

test('Realign refuses a wrong-level hit without altering tracking, then works upstairs', (t) => {
  const { ar, elements } = simulateAr(t, nav, opposite.position, door, places);
  ar.lastPos = opposite.position;
  ar.setPhase('realign');
  const original = ar.T;
  assert.ok(!ar.choices.includes(above));
  ar.selected = above;
  ar.hit = opposite.position;
  ar.viewerY = 1.4;
  ar.mark();
  assert.equal(ar.phase, 'realign');
  assert.equal(ar.T, original);
  assert.deepEqual(ar.heights, [1.4]);
  assert.match(elements['ar-step'].textContent, /Start over/);
  ar.lastPos = above.position;
  ar.setPhase('realign');
  assert.equal(ar.selected, above);
  ar.hit = [2.3, 3, 1.8];
  ar.viewerY = 4.4;
  ar.mark();
  assert.equal(ar.phase, 'guide');
  assert.ok(Math.abs(ar.T.t[0] + 0.3) < 1e-8);
  assert.equal(ar.T.t[1], 0);
  assert.equal(ar.route, null);
});

test('Start over upstairs forgets the old floor height and suggests two upstairs marks', (t) => {
  const far = { name: 'Upper landing', floor: 1, position: [5.2, 3, 1.8] };
  const { ar } = simulateAr(t, nav, opposite.position, door, [...places, far]);
  ar.lastPos = above.position;
  ar.floorY = 0;
  ar.setPhase('realign');
  ar.setPhase('here');
  assert.equal(ar.selected, above);
  ar.viewer = [2, 4.4, 1.8];
  ar.viewerY = 4.4;
  ar.mark();
  assert.equal(ar.phase, 'point');
  assert.equal(ar.selected, far);
  ar.hit = far.position;
  ar.mark();
  assert.equal(ar.phase, 'guide');
  assert.ok(Math.abs(ar.T.t[1]) < 1e-8);
});

test('Realign never invites a mark on another level when the current floor has no pins', (t) => {
  const { ar, elements } = simulateAr(t, nav, opposite.position, door, [door, opposite]);
  ar.lastPos = above.position;
  ar.setPhase('realign');
  assert.equal(elements['ar-mark'].hidden, true);
  assert.match(elements['ar-step'].textContent, /no named places on this floor/i);
  assert.equal(elements['ar-restart'].hidden, false);
});
