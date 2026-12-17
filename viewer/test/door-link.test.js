import { test } from 'node:test';
import assert from 'node:assert/strict';
import { applyLink, doorLink, invertLink } from '../src/transfers.js';

// Door 3011 as photographed from the corridor and from the auditorium.
const corridor = [{ texture: 'auditorium-door-plane.jpg', corners: [[1.184, 2.147, -6.1438], [1.184, 2.147, -5.1298], [1.184, 0.034, -6.1438], [1.184, 0.034, -5.1298]] }];
const hall = [{ texture: 'hall-exit-plane.jpg', corners: [[-0.627, 2.257, -0.5784], [0.548, 2.257, -0.5737], [-0.627, 0.026, -0.5784], [0.548, 0.026, -0.5737]] }];
const door = { id: 'auditorium-door', position: [0.3139, 0, -5.4773] };
const exit = { id: 'hall-exit', position: [-0.05, 0, -0.06] };

test('the auditorium lies beyond door 3011, turned a quarter and one wall away', () => {
  const link = doorLink(corridor, door, hall, exit);
  const near = (a, b, tol = 0.01) => a.forEach((v, i) => assert.ok(Math.abs(v - b[i]) < tol, `${a} vs ${b}`));
  near(applyLink(link, 0, 0), [1.91, -5.677]); // x_out = z + 1.91, z_out = -x - 5.677
  near(applyLink(link, -10, 8.5), [10.41, 4.323], 0.06); // the hall's plane is 0.2 degrees off square
  near(applyLink(invertLink(link), ...applyLink(link, -3, 2)), [-3, 2]);
  near(applyLink(doorLink(hall, exit, corridor, door), 1.334, -5.637), applyLink(invertLink(link), 1.334, -5.637));
});

test('a door without its photo plane gives no link', () => {
  assert.equal(doorLink([], door, hall, exit), null);
});
