import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { align, checkMarks, shiftTo, toModel, toPhone } from '../src/ar-math.js';
import { cumulative, nextCue, pointAt, routeProgress } from '../src/path.js';
import { NavGrid, nearestFloorIndex } from '../src/nav.js';
import { Router } from '../src/route.js';
import { POINT_MIN, alignmentPair, alignmentPlaces, inSight, nearestPlace, pointTarget } from '../src/ar-places.js';

const close = (a, b, tol = 1e-9) => a.forEach((v, i) => assert.ok(Math.abs(v - b[i]) < tol, `${a} vs ${b}`));

test('a surveyed floor uses visible thresholds for alignment and keeps the walking stops intact', () => {
  const door = (x) => ({ floor: 0, position: [x, 0, 1], arMark: { position: [x, 0, 0], hint: 'Aim at the sill.' } });
  const left = door(0), right = door(6);
  const upstairs = { floor: 1, position: [0, 3, 1] };
  const bad = { ...door(4), position: [4, 0, 9] };
  const choices = alignmentPlaces([left, right, bad, upstairs]);
  assert.deepEqual(choices.map(p => p.position), [[0, 0, 0], [6, 0, 0], [0, 3, 1]]);
  assert.equal(choices[0].markHint, 'Aim at the sill.');
  assert.deepEqual(left.position, [0, 0, 1]);
  assert.deepEqual(alignmentPlaces([left, bad]), [left, bad]);
});

test('two marks recover the turn and shift between phone and model', () => {
  const truth = { yaw: 2.1, t: [4, -0.3, -7] };
  const places = [[1, 0, 2], [9, 0, -3], [-4, 3, 6]];
  const marks = places.map((model) => ({ model, phone: toPhone(truth, model) }));
  const fit = align(marks.slice(0, 2));
  assert.ok(Math.abs(fit.yaw - truth.yaw) < 1e-9);
  close(fit.t, truth.t);
  close(toModel(fit, marks[2].phone), places[2]);
  assert.ok(Math.abs(fit.modelSpan - Math.hypot(8, 5)) < 1e-9);
  assert.ok(Math.abs(fit.phoneSpan - fit.modelSpan) < 1e-9);
  assert.ok(fit.misfit < 1e-9);
  assert.equal(checkMarks(fit), null);
});

test('toPhone undoes toModel', () => {
  const T = { yaw: -0.7, t: [1, 2, 3] };
  close(toPhone(T, toModel(T, [5, -1, 8])), [5, -1, 8]);
});

test('marks too close or at the wrong places are refused', () => {
  const T = { yaw: 0.4, t: [0, 0, 0] };
  const near = align([[0, 0, 0], [1.5, 0, 1]].map((model) => ({ model, phone: toPhone(T, model) })));
  assert.match(checkMarks(near), /at least 3 m apart/);
  // The visitor stood at the wrong second place: 8 m in the model, 5 m marked.
  const wrong = align([{ model: [0, 0, 0], phone: [0, 0, 0] }, { model: [8, 0, 0], phone: [5, 0, 0] }]);
  assert.match(checkMarks(wrong), /mark again/);
});

test('a fresh mark corrects drift without changing the heading', () => {
  const T = { yaw: 1.2, t: [3, 0, 1] };
  const drifted = shiftTo(T, [10, 0, 10], [0.5, 0, -0.2]);
  assert.equal(drifted.yaw, T.yaw);
  close(toModel(drifted, [0.5, 0, -0.2]), [10, 0, 10]);
});

test('matching horizontal spans cannot hide a mark on a table or another floor', () => {
  const pair = (y) => align([
    { model: [0, 3, 0], phone: [0, 0, 0] },
    { model: [6, 3, 0], phone: [6, y, 0] },
  ]);
  assert.equal(checkMarks(pair(0.08)), null);
  assert.match(checkMarks(pair(0.8)), /floor/i);
  assert.match(checkMarks(pair(-3)), /floor/i);
});

test('route geometry: points along the route and progress', () => {
  const points = [[0, 0, 0], [0, 0, -4], [3, 0, -4]];
  close(pointAt(points, 2), [0, 0, -2]);
  close(pointAt(points, 5.5), [1.5, 0, -4]);
  close(pointAt(points, 99), [3, 0, -4]);
  assert.deepEqual(cumulative(points), [0, 4, 7]);
  const p = routeProgress(points, { x: 0.3, y: 0, z: -1 });
  assert.ok(Math.abs(p.along - 1) < 1e-9 && p.index === 0);
});

test('turn cues: facing -Z, a bend to +X is a right turn and to -X a left turn', () => {
  const floorOf = () => 0;
  assert.deepEqual(nextCue([[0, 0, 0], [0, 0, -4], [3, 0, -4]], 1, floorOf), { kind: 'right', in: 3 });
  assert.deepEqual(nextCue([[0, 0, 0], [0, 0, -4], [-3, 0, -4]], 0, floorOf), { kind: 'left', in: 4 });
  // A gentle bend is not a turn.
  assert.equal(nextCue([[0, 0, 0], [0, 0, -4], [1, 0, -8]], 0, floorOf).kind, 'straight');
  // Past the bend, the rest is straight.
  assert.deepEqual(nextCue([[0, 0, 0], [0, 0, -4], [3, 0, -4]], 4.5, floorOf), { kind: 'straight', in: 2.5 });
});

test('a short diagonal off a door is not a turn, but a nearby corner still is', () => {
  const route = [[15, 0, -0.1], [14.6, 0, 0.3], [8.6, 0, 0.2], [8, 0, -0.2]];
  assert.equal(nextCue(route, 0, () => 0).kind, 'straight');
  assert.equal(nextCue(route.toReversed(), 0, () => 0).kind, 'straight');
  assert.deepEqual(nextCue([[0, 0, 0], [0, 0, -0.5], [3, 0, -0.5]], 0, () => 0), { kind: 'right', in: 0.5 });
});

test('a cross-floor route announces the stairs before the bends of the landing', () => {
  const walk = [[0, 0, 0], [0, 0, -3], [0, 1.5, -5], [2, 1.5, -5], [2, 3, -3]];
  const level = (y) => y === 0 ? 0 : y === 3 ? 1 : null;
  assert.deepEqual(nextCue(walk, 0, level), { kind: 'floor', to: 1, in: 3 });
  assert.deepEqual(nextCue(walk.toReversed(), 0, level), { kind: 'floor', to: 0, in: 0 });
  const fixture = new URL('../public/scenes/test-house/', import.meta.url);
  const read = (name) => readFileSync(new URL(name, fixture));
  const manifest = JSON.parse(read('manifest.json'));
  const bin = read('nav.bin');
  const nav = new NavGrid(manifest.nav, new Int16Array(bin.buffer, bin.byteOffset, bin.length / 2));
  const floors = manifest.floors;
  assert.ok(floors.length >= 2, 'fixture has two floors');
  const pois = JSON.parse(read('pois.json')).filter((p) => p.position);
  const a = pois.find((p) => p.floor === 0), b = pois.find((p) => p.floor === 1);
  const route = new Router(nav, floors).find(a.position, b.position);
  assert.ok(route.points.length > 1);
  const floorOf = (y) => {
    const i = nearestFloorIndex(floors, y);
    return Math.abs(floors[i].y - y) < 0.3 ? i : null;
  };
  const along = cumulative(route.points);
  // Walk the route in 0.5 m steps; before the climb, some cue must name floor 1.
  let sawStairs = false;
  for (let s = 0; s < along.at(-1); s += 0.5) {
    const cue = nextCue(route.points, s, floorOf, 25, along);
    if (cue.kind === 'floor') {
      assert.equal(cue.to, 1);
      sawStairs = true;
    }
  }
  assert.ok(sawStairs);
});

test('AR setup suggests where you stand and an exact spot in sight to point at', () => {
  const fixture = new URL('../public/scenes/test-house/', import.meta.url);
  const read = (name) => readFileSync(new URL(name, fixture));
  const manifest = JSON.parse(read('manifest.json'));
  const bin = read('nav.bin');
  const nav = new NavGrid(manifest.nav, new Int16Array(bin.buffer, bin.byteOffset, bin.length / 2));
  const pois = JSON.parse(read('pois.json')).filter((p) => p.position);
  const byId = (id) => pois.find((p) => p.id === id);
  assert.equal(alignmentPair(byId('entrance'), byId('pillar')), true);
  assert.equal(alignmentPair(byId('entrance'), byId('welcome-room')), false);
  assert.equal(alignmentPair(byId('pillar'), byId('reading-room')), false);
  // Nearest place to the spawn, and floor 1 never wins on the ground floor even if closer in plan.
  assert.equal(nearestPlace(pois, [2.5, 0, 2]).id, 'entrance');
  assert.equal(nearestPlace(pois, [4.2, 0, 2.3]).id, 'welcome-room');
  assert.equal(nearestPlace(pois, [3.1, 3.05, 2.2]).id, 'reading-room');
  // From the entrance a wall hides the rest of the floor: the pillar (an exact spot, 6.6 m) is the one to walk
  // to, ahead of the corridor zone that is nearer.
  const target = pointTarget(nav, pois, byId('entrance').position, [byId('entrance')]);
  assert.deepEqual([target.place.id, target.inSight], ['pillar', false]);
  assert.ok(target.distance >= POINT_MIN);
  // In the open gallery the pillar is in sight, but too close (1.7 m) to fix the turn well.
  assert.equal(inSight(nav, byId('east-gallery').position, byId('pillar').position), true);
  assert.notEqual(pointTarget(nav, pois, byId('east-gallery').position, [byId('east-gallery')]).place.id, 'pillar');
  // On an open floor (20 m × 5 m) the spot nearest 6 m away wins among those in sight; a room at 6 m does not.
  const open = new NavGrid({ origin: [0, 0], cell: 0.5, width: 40, depth: 10, layers: 1 }, new Int16Array(400));
  const spots = [
    { id: 'here', category: 'item', position: [1, 0, 1] },
    { id: 'six', category: 'item', position: [7, 0, 1] },
    { id: 'three', category: 'item', position: [1, 0, 4] },
    { id: 'room', category: 'room', position: [1, 0, 7.5] },
  ];
  assert.deepEqual(pointTarget(open, spots, spots[0].position, [spots[0]]), { place: spots[1], distance: 6, inSight: true });
  // A wall across x = 4 (every row) hides the 6 m spot; the 3 m one is then the best in sight.
  for (let r = 0; r < 10; r++) open.data[r * 40 + 8] = -32768;
  assert.equal(pointTarget(open, spots, spots[0].position, [spots[0]]).place.id, 'three');
  // Places upstairs are never offered from the ground floor, and a wall blocks the line of sight.
  assert.equal(inSight(nav, byId('entrance').position, byId('reading-room').position), false);
  const outside = [manifest.nav.origin[0] + 0.05, 0, manifest.nav.origin[1] + 0.05];
  assert.equal(inSight(nav, byId('entrance').position, outside), false);
  assert.equal(inSight(nav, byId('entrance').position, byId('welcome-room').position), true);
});
