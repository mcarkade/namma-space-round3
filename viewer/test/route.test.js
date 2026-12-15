import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { NavGrid, NOT_WALKABLE, BODY_RADIUS } from '../src/nav.js';
import { Router } from '../src/route.js';

const fixture = new URL('../public/scenes/test-house/', import.meta.url);
const read = (name) => readFileSync(new URL(name, fixture));
const manifest = JSON.parse(read('manifest.json'));
const bin = read('nav.bin');
const house = new NavGrid(manifest.nav, new Int16Array(bin.buffer, bin.byteOffset, bin.length / 2));
const houseRouter = new Router(house, manifest.floors);
const pois = JSON.parse(read('pois.json'));

function assertWalkable(nav, route) {
  let height = route.points[0][1];
  for (let i = 1; i < route.points.length; i++) {
    const [x, , z] = route.points[i - 1];
    const [tx, ty, tz] = route.points[i];
    const count = Math.max(1, Math.ceil(Math.hypot(tx - x, tz - z) / (nav.cell / 8)));
    for (let j = 0; j <= count; j++) {
      const px = x + (tx - x) * j / count, pz = z + (tz - z) * j / count;
      height = nav.stand(px, pz, height);
      assert.notEqual(height, null, `blocked at ${px}, ${pz}`);
    }
    assert.equal(height, ty);
  }
}

test('route keeps body clearance around the pillar and through doorways', () => {
  assert.equal(house.radius, BODY_RADIUS);
  const route = houseRouter.find([9.1, 0, 1.2], [9.1, 0, 2.9]);
  assert.equal(route.exact, true);
  assert.ok(route.length > 1.7);
  assert.ok(route.points.length < 15);
  assertWalkable(house, route);
  assertWalkable(house, houseRouter.find(manifest.spawn.position, [10.6, 0, 2.9]));
});

test('route follows test-house stairs in both directions, retaining the changing heights', () => {
  const target = [3.15, 3.05, 2.2];
  for (const [a, b, floors] of [[manifest.spawn.position, target, [0, 1]], [target, manifest.spawn.position, [1, 0]]]) {
    const route = houseRouter.find(a, b);
    assert.equal(route.exact, true);
    assert.deepEqual(route.floors, floors);
    const stairPoints = route.points.filter(([, y]) => y > 0 && y < 3.05);
    assert.ok(stairPoints.length > 20);
    assert.ok(stairPoints.every(([x, , z]) => x >= 7 && x < 11.7 && z > 5.7 && z < 6.9));
    assertWalkable(house, route);
  }
});

test('unreachable target returns the nearest reachable cell centre', () => {
  const width = 40, depth = 30;
  const data = new Int16Array(width * depth);
  for (let r = 0; r < depth; r++) data[r * width + 19] = NOT_WALKABLE;
  const nav = new NavGrid({ origin: [0, 0], cell: 0.05, width, depth, layers: 1 }, data);
  const route = new Router(nav).find([0.425, 0, 0.775], [1.625, 0, 0.775]);
  assert.equal(route.exact, false);
  // The last cell whose centre keeps the body clear of the wall at x = 0.95.
  assert.deepEqual(route.points.at(-1), [nav.cellX(Math.floor((0.95 - BODY_RADIUS) / 0.05 - 0.5)), 0, nav.cellZ(15)]);
  assertWalkable(nav, route);
});

test('diagonals cannot connect blocked corners even with zero body radius', () => {
  const nav = new NavGrid({ origin: [0, 0], cell: 0.05, width: 2, depth: 2, layers: 1 },
    new Int16Array([0, NOT_WALKABLE, NOT_WALKABLE, 0]), { radius: 0 });
  const route = new Router(nav).find([0.025, 0, 0.025], [0.075, 0, 0.075]);
  assert.equal(route.exact, false);
  assert.equal(route.length, 0);
});

test('routing uses the directional walking step limits', () => {
  const width = 40, depth = 20;
  for (const [step, canClimb, canDescend] of [[300, true, true], [301, false, false]]) {
    const data = Int16Array.from({ length: width * depth }, (_, i) => i % width < 20 ? 0 : step);
    const nav = new NavGrid({ origin: [0, 0], cell: 0.05, width, depth, layers: 1 }, data);
    const router = new Router(nav);
    const a = [0.625, 0, 0.525], b = [1.425, step / 1000, 0.525];
    assert.equal(router.find(a, b).exact, canClimb, `climbing ${step} mm`);
    assert.equal(router.find(b, a).exact, canDescend, `descending ${step} mm`);
  }
});

test('route can end at a standable point whose cell centre is blocked', () => {
  const width = 20, depth = 20;
  const data = Int16Array.from({ length: width * depth }, (_, i) => i % width < 2 ? NOT_WALKABLE : 0);
  const nav = new NavGrid({ origin: [0, 0], cell: 0.1, width, depth, layers: 1 }, data, { radius: 0.27 });
  const target = [0.48, 0, 1.05];
  assert.equal(nav.stand(0.45, target[2], 0), null);
  const route = new Router(nav).find([1.15, 0, 1.05], target);
  assert.equal(route.exact, true);
  assert.deepEqual(route.points.at(-1), target);
  assertWalkable(nav, route);
});

test('every test-house POI is reachable from spawn', () => {
  for (const poi of pois) {
    const route = houseRouter.find(manifest.spawn.position, poi.position);
    assert.equal(route.exact, true, poi.name);
    assert.equal(route.floors.at(-1), poi.floor, poi.name);
    assertWalkable(house, route);
  }
});
