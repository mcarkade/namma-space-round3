import test from 'node:test';
import assert from 'node:assert/strict';
import { smallLabels, wallAngle } from '../src/minimap.js';
import { routeDetail } from '../src/wayfinding.js';

const measure = (text) => text.length * 10;
const pin = (name, px, py) => ({ poi: { name }, px, py });
const options = { width: 256, height: 224, gap: 13, half: 12, measure };
const dotsOf = (pins) => pins.map(({ px, py }) => [px, py, 9]);

test('route detail splits distance from time so a narrow panel never starts a line with "·"', () => {
  assert.deepEqual(routeDetail(23, true).slice(0, 1), ['To door · 23 m']);
  assert.match(routeDetail(23, true)[1], /^about \d+ s$/);
  assert.deepEqual(routeDetail(7.2, false).slice(0, 1), ['7.2 m']);
  assert.match(routeDetail(200, false)[1], /^about \d+ min \d+ s$/);
});

test('corner-map names never cover a neighbouring pin', () => {
  // Lift lobby: Lift 2 sits right of Lift 1, so Lift 1's name goes left instead of over it.
  const pins = [pin('Lift 1', 120, 160), pin('Lift 2', 160, 160)];
  const labels = smallLabels(pins, dotsOf(pins), options);
  const lift1 = labels.find((l) => l.label === 'Lift 1');
  assert.ok(lift1.lx + lift1.w <= 120 - 9, 'Lift 1 is named on its free side');
  for (const l of labels) {
    for (const { px, py } of pins) {
      assert.ok(!(px + 9 > l.lx && px - 9 < l.lx + l.w && Math.abs(py - l.py) < 12 + 9), `${l.label} clears the pin at ${px}`);
    }
  }
});

test('a crowded corner map shows the nearest names without overlaps or clipping', () => {
  const pins = [pin('Staircase by lifts', 40, 100), pin('Gents', 30, 104), pin('Lift 1', 128, 160),
    pin('Tech Room', 12, 2), pin('Door 1396', 12, 216)];
  const labels = smallLabels(pins, [...dotsOf(pins), [128, 160, 12]], { ...options, near: [128, 160] });
  assert.equal(labels[0].label, 'Lift 1');
  for (let i = 0; i < labels.length; i++) {
    for (const m of labels.slice(i + 1)) {
      const l = labels[i];
      assert.ok(!(l.lx < m.lx + m.w && l.lx + l.w > m.lx && Math.abs(l.py - m.py) < 25), `${l.label} and ${m.label} overlap`);
    }
  }
  assert.ok(labels.every((l) => l.lx >= 0 && l.lx + l.w <= options.width), 'names stay on the map');
  assert.ok(labels.every((l) => l.py >= options.half && l.py + options.half <= options.height));
});

test('the big map squares to the walls, not to the principal axis of an irregular room', () => {
  // A 10 degree hall with a side lobby: its principal axis is well off its walls.
  const size = 240, mask = new Uint8Array(size * size), a = (10 * Math.PI) / 180;
  for (let r = 0; r < size; r++) {
    for (let c = 0; c < size; c++) {
      const x = c - 120, z = r - 120;
      const u = Math.cos(a) * x + Math.sin(a) * z, v = -Math.sin(a) * x + Math.cos(a) * z;
      mask[r * size + c] = (Math.abs(u) < 80 && Math.abs(v) < 50) || (u > 20 && u < 60 && v > 0 && v < 100) ? 1 : 0;
    }
  }
  assert.ok(Math.abs(wallAngle(mask, size, size) - a) < (1 * Math.PI) / 180);
});
