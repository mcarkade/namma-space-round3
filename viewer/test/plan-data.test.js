import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { newFloor, readPlaceDraft, readPlan, scaleFromPoints, writePlan } from '../src/plan.js';

const throwsWith = (fn, text) => assert.throws(fn, (e) => e.message.includes(text));

const floor = {
  floor: 'FF',
  image: 'plans/first floor.jpg',
  metres_per_unit: 0.025,
  walkable: [
    { kind: 'corridor', points: [[0, 0], [100, 0], [100, 100]], width_m: 2 },
    { kind: 'area', points: [[0, 0], [20, 0], [20, 20]] },
  ],
  stairs: [{ id: 'A', at: [100, 100], to: ['SF'] }],
  lifts: [{ id: 'L1', at: [10, 0] }],
  markers: [{ id: 'M2', at: [20, 0] }],
  places: [
    { name: 'VK 165', category: 'room', aliases: ['165'], at: [20, 30], door: [20, 0] },
    { name: 'Help desk', category: 'facility', aliases: [], at: [10, 0] },
  ],
};

describe('floor plans', () => {
  test('sets the scale with the straight-line distance between two image points', () => {
    assert.equal(scaleFromPoints([12, 9], [15, 13], 2.5), 0.5);
    assert.equal(scaleFromPoints([15, 13], [12, 9], 2.5), 0.5);
  });

  test('writes only the plan fields and reads them back, including optional images and doors', () => {
    const second = { ...floor, floor: 'SF', stairs: [{ id: 'A', at: [30, 20], to: ['FF'] }], image: undefined };
    const draft = [{ ...floor, name: 'Reading rooms', asset: 'local-image' }, second];
    const expected = { version: 1, floors: [floor, JSON.parse(JSON.stringify(second))] };
    const json = writePlan(draft);
    assert.deepEqual(JSON.parse(json), expected);
    assert.deepEqual(readPlan(json), expected.floors);
    assert.equal(writePlan(readPlan(json)), json);
  });

  test('explains how to fix missing scale and invalid geometry', () => {
    throwsWith(() => scaleFromPoints([3, 4], [3, 4], 2), 'Choose two different points on the plan.');
    throwsWith(() => scaleFromPoints([0, 0], [3, 4], 0), 'Enter a distance greater than zero in metres.');
    throwsWith(() => writePlan([newFloor('ff', 'Reading rooms', [])]), 'Reading rooms. Set the scale using a known distance.');
    throwsWith(() => writePlan([{ ...floor, walkable: [] }]), 'Trace a corridor or an open area before downloading.');
    throwsWith(() => writePlan([{ ...floor, walkable: [{ ...floor.walkable[0], width_m: -1 }] }]), 'Enter a corridor width greater than zero in metres.');
    throwsWith(() => writePlan([{ ...floor, walkable: [{ kind: 'area', points: [[0, 0], [1, 1], [2, 2]] }] }]), 'Draw the corners around an open area.');
  });

  test('rejects invalid files, repeated survey floors and stairs leading to the same floor', () => {
    throwsWith(() => readPlan('invalid json'), 'This file could not be read. Choose a plan.json file.');
    throwsWith(() => writePlan([floor, { ...floor, floor: '1F' }]), 'Each floor needs its own survey floor code.');
    throwsWith(() => writePlan([{ ...floor, stairs: [{ id: 'A', at: [0, 0], to: ['1F'] }] }]), 'Choose which other floor the stairs lead to.');
  });

  test('reads the pins and review names for the loaded image without requiring scale or traces', () => {
    const source = {
      floor: '1F', image: 'first floor.jpg', image_size: [100, 100], metres_per_unit: null,
      places: [{ ...floor.places[0], door: undefined, read_text: '165' }],
      missing_names: ['Lift'], unmatched_labels: [{ text: 'Not to scale', at: [10, 10] }],
    };
    const json = () => JSON.stringify({ version: 1, floors: [source] });
    const { door, ...place } = floor.places[0];
    assert.deepEqual(readPlaceDraft(json(), floor, 100, 100), { places: [place], missing: ['Lift'], unmatched: ['Not to scale'] });
    throwsWith(() => readPlaceDraft(json(), floor, 99, 100), 'this floor and the image currently open');
    throwsWith(() => readPlaceDraft(json(), { ...floor, image: 'other.jpg' }, 100, 100), 'this floor and the image currently open');
    throwsWith(() => readPlaceDraft(json(), { ...floor, floor: 'GF' }, 100, 100), 'this floor and the image currently open');
    source.places[0].at = [100, 20];
    throwsWith(() => readPlaceDraft(json(), floor, 100, 100), 'draft JSON');
  });
});
