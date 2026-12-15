import test from 'node:test';
import assert from 'node:assert/strict';
import { placeLink } from '../src/navigation-ui.js';
import { PoiStore } from '../src/pois.js';

const poi = { id: 'room-214', name: 'Room 214', category: 'room', aliases: [], position: [1, 3, 2], floor: 1 };
const memory = () => {
  const data = new Map();
  return () => ({ getItem: (k) => data.get(k) ?? null, setItem: (k, v) => data.set(k, v) });
};

test('a place link keeps the page and replaces every other parameter', () => {
  const url = new URL(placeLink('https://example.app/viewer/?debug=1&lock=0&scene=old#x', 'hostel', 'room 214'));
  assert.equal(url.origin + url.pathname, 'https://example.app/viewer/');
  assert.deepEqual([...url.searchParams], [['scene', 'hostel'], ['poi', 'room 214']]);
  assert.equal(url.hash, '');
});

test('only places in the published pois.json can be shared', () => {
  const store = new PoiStore('hostel', [poi], memory());
  assert.equal(store.sceneId, 'hostel');
  assert.equal(store.isPublished('room-214'), true);
  store.put({ ...poi, id: 'local', name: 'Local' });
  assert.equal(store.isPublished('local'), false);
  store.put({ ...poi, name: 'Room 214 (renamed)' });
  assert.equal(store.isPublished('room-214'), true);
  store.remove('room-214');
  assert.equal(store.isPublished('room-214'), false);
});
