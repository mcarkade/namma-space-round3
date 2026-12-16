import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { liftPairs, sceneTransfer, onFloor } from '../src/transfers.js';
import { canShareQr } from '../src/navigation-ui.js';
import { NavGrid } from '../src/nav.js';
import { PoiStore, doorChecked, labelPosition, mapPin, missingPlaces, placePhoto, searchPois, walkablePin } from '../src/pois.js';

const shipped = JSON.parse(readFileSync(new URL('../public/scenes/test-house/pois.json', import.meta.url)));
const floors = [{ name: 'Ground floor' }, { name: 'First floor' }];
const from = { x: 2.5, y: 0, z: 2 };
const copy = (p, fields) => ({ ...p, ...fields });
const draft = { id: 'draft', name: 'Draft', category: 'room', aliases: [], position: null, floor: null };

test('a label can sit over a step without moving the walking stop, and falls back if the pin moves away', () => {
  const step = { position: [1, 0, 1], labelPosition: [1.5, 0.35, 1] };
  assert.deepEqual(labelPosition(step), step.labelPosition);
  assert.deepEqual(step.position, [1, 0, 1]);
  assert.equal(labelPosition({ ...step, position: [5, 0, 1] }), null);
  assert.equal(labelPosition({ ...step, labelPosition: [1, NaN, 0] }), null);
  assert.equal(labelPosition(draft), null);
});

test('room numbers can be typed without a space and do not autocorrect to the opposite door', () => {
  const rooms = ['VK 168', 'VK 268', 'VK 269'].map((name) => ({ ...shipped[0], name, aliases: [] }));
  for (const term of ['VK268', 'vk 268', 'VK-268', '268']) {
    assert.deepEqual(searchPois(rooms, term, floors, from).map(({ poi }) => poi.name), ['VK 268']);
  }
  assert.equal(searchPois(rooms, 'vk 26', floors, from).length, 2);
  assert.equal(searchPois(rooms, 'vk 260', floors, from).length, 0);
});

test('search ranks exact names and matches aliases, case, and a typo for every sample POI', () => {
  for (const poi of shipped) {
    assert.equal(searchPois(shipped, poi.name.toUpperCase(), floors, from)[0].poi.id, poi.id);
    assert.equal(searchPois(shipped, poi.aliases[0], floors, from)[0].poi.id, poi.id);
    assert.ok(searchPois(shipped, 'X' + poi.name.slice(1), floors, from).some((r) => r.poi.id === poi.id));
  }
  assert.equal(searchPois(shipped, 'raeding room', floors, from)[0].poi.id, 'reading-room');
  assert.equal(searchPois(shipped, 'redign room', floors, from)[0].poi.id, 'reading-room');
  assert.equal(searchPois(shipped, 'facility', floors, from)[0].poi.category, 'facility');
  assert.equal(searchPois(shipped, 'first floor', floors, from)[0].poi.floor, 1);
});

test('duplicate names appear on both floors with their floor labels', () => {
  const name = 'Help desk';
  const list = [copy(shipped[0], { name }), copy(shipped.at(-1), { name })];
  assert.deepEqual(searchPois(list, name, floors, from).map((r) => r.floor), ['Ground floor', 'First floor']);
  assert.equal(searchPois(list, 'Help desk first', floors, from)[0].poi.floor, 1);
  assert.deepEqual(searchPois(list, 'helpdesk', floors, from).map((r) => r.floor), ['Ground floor', 'First floor']);
});

test('local POI edits, drafts and deletions persist by scene without replacing new shipped POIs', () => {
  const data = new Map();
  const storage = () => ({ getItem: (k) => data.get(k), setItem: (k, v) => data.set(k, v) });
  const initial = new PoiStore('house', shipped, storage);
  const moved = copy(shipped[0], { name: 'New name', position: [1, 0, 3] });
  initial.put(moved);
  initial.put(draft);
  initial.remove(shipped[1].id);
  const added = copy(shipped[0], { id: 'new' });
  const restored = new PoiStore('house', [...shipped, added], storage).list();
  assert.deepEqual(restored.find((p) => p.id === moved.id), moved);
  assert.deepEqual(restored.find((p) => p.id === draft.id), draft);
  assert.deepEqual(restored.find((p) => p.id === added.id), added);
  assert.ok(!restored.some((p) => p.id === shipped[1].id));
  assert.deepEqual(new PoiStore('other', shipped, storage).list(), shipped);
  const newMap = new PoiStore('house', shipped, storage, 'different-walking-grid');
  assert.deepEqual(newMap.list(), shipped);
  newMap.put(draft);
  assert.deepEqual(new PoiStore('house', shipped, storage, 'different-walking-grid').list(), [...shipped, draft]);
});

test('export/import round-trips removals, Unicode, and unplaced names', () => {
  const src = new PoiStore('house', shipped, () => null);
  src.remove(shipped[0].id);
  src.put(copy(draft, { name: 'ಕನ್ನಡ' }));
  const dst = new PoiStore('copy', shipped, () => null);
  dst.import(src.export());
  assert.deepEqual(dst.list(), src.list());
  assert.throws(() => dst.import('[{}]'));
  assert.deepEqual(dst.list(), src.list());
});

test('map placement uses exact grid height on the chosen floor, even above another room', () => {
  const { nav: meta, floors } = JSON.parse(readFileSync(new URL('../public/scenes/test-house/manifest.json', import.meta.url)));
  const bytes = readFileSync(new URL('../public/scenes/test-house/nav.bin', import.meta.url));
  const nav = new NavGrid(meta, new Int16Array(bytes.buffer, bytes.byteOffset, bytes.length / 2));
  const pixel = { x: 3.15, y: Math.fround(3.05), z: 2.2, level: 1 };
  const upstairs = mapPin(nav, floors, pixel);
  assert.deepEqual(upstairs, { position: [3.15, 3.05, 2.2], floor: 1 });
  assert.ok(walkablePin(nav, floors, upstairs));
  assert.equal(walkablePin(nav, floors, { ...upstairs, floor: 0 }), false);
  assert.equal(mapPin(nav, floors, { ...pixel, level: 0 }), null);
  assert.equal(mapPin(nav, floors, { ...pixel, x: -1 }), null);
  assert.equal(mapPin(nav, floors, null), null);
});

test('survey duplicates are counted separately by floor and unplaced names stay on the list', () => {
  const roster = [0, 1, 1].map((floor) => ({ name: 'Help desk', floor }));
  const placed = { name: ' HELP   desk ', position: [0, 3, 0], floor: 1 };
  assert.deepEqual(missingPlaces(roster, [placed, { ...draft, name: 'Help desk' }]), roster.slice(0, 2));
});

test('a door review belongs to the checked name, mark, floor and location, not just an ID', () => {
  const original = { ...shipped[0], capture_mark: 'M3' };
  const pin = { ...original, door_review: { ...original } };
  assert.equal(doorChecked(original), false);
  assert.equal(doorChecked({ ...pin, aliases: ['Main entrance'] }), true);
  for (const change of [{ name: 'West entrance' }, { floor: 1 }, { position: [1, 0, 2] }, { capture_mark: 'M4' }]) {
    assert.equal(doorChecked({ ...pin, ...change }), false);
  }
});

test('importing raw suggestions or a list with a mismatched floor leaves the draft intact', () => {
  const store = new PoiStore('house', shipped, () => null);
  store.put(draft);
  const original = store.export();
  const levels = [{ y: 0 }, { y: 3.05 }];
  for (const item of [{ floor: 1 }, { floor: 4 }, { source: 'sign' }, { source: 'capture_mark' }, { source: 'object' }]) {
    assert.throws(() => store.import(JSON.stringify([{ ...shipped[0], ...item }]), levels));
    assert.equal(store.export(), original);
  }
});

test('blocked storage getter, reads and writes leave working in-memory edits', () => {
  const deny = () => { throw new Error('denied'); };
  for (const storage of [deny, () => ({ getItem: deny, setItem: deny })]) {
    const store = new PoiStore('house', shipped, storage);
    store.put(draft);
    assert.equal(store.persisted, false);
    assert.ok(store.list().some((p) => p.id === draft.id));
    store.remove(draft.id);
    assert.ok(!store.list().some((p) => p.id === draft.id));
    store.import(JSON.stringify([draft]));
    assert.deepEqual(store.list(), [draft]);
  }
});

test('place photos stay in the scene folder and survive editing', () => {
  const store = new PoiStore('house', shipped, () => null);
  const room = { ...shipped[0], photo: 'Door-01.webp' };
  store.put(room);
  const { photo } = JSON.parse(store.export()).find(p => p.id === room.id);
  assert.equal(placePhoto('house', photo), './scenes/house/photos/Door-01.webp');
  for (const bad of [null, '', '../abc.jpg', 'https://example.org/a.jpg', 'x.svg', ['x.png']]) {
    assert.equal(placePhoto('house', bad), null);
  }
});

test('QR sharing needs a published destination and a hosted HTTPS address', () => {
  const store = new PoiStore('house', [draft], () => null);
  store.put({ ...draft, floor: 0, position: [1, 0, 2] });
  assert.equal(store.isPublished(draft.id), false);
  const edited = new PoiStore('house', shipped, () => null);
  edited.put({ ...shipped[0], position: [1.5, 0, 2] });
  assert.equal(edited.isPublished(shipped[0].id), false);
  assert.equal(canShareQr(new URL('https://viewer.example.org')), true);
  for (const url of ['http://localhost:8080', 'https://localhost', 'https://127.0.0.1', 'https://[::1]', 'https://test.local']) {
    assert.equal(canShareQr(new URL(url)), false);
  }
});

test('lift stops must be explicit, unique and served by the same lift', () => {
  const entry = { ...shipped[0], lift: 'north' };
  const exit = { ...shipped.at(-1), lift: 'north' };
  assert.deepEqual(liftPairs([entry, exit], 0, 1), [{ entry, exit }]);
  assert.deepEqual(liftPairs([entry, { ...exit, lift: 'south' }], 0, 1), []);
  assert.deepEqual(liftPairs([entry, entry, exit], 0, 1), []);
  assert.deepEqual(liftPairs([entry, exit], 0, 0), []);
  assert.deepEqual(liftPairs(shipped, 0, 1), []);
  assert.equal(onFloor({ exact: true, floors: [0, 1, 0] }, 0), false);
  assert.equal(onFloor({ exact: false, floors: [0] }, 0), false);
});

test('a building link can only open a named entrance in a different local scene', () => {
  const connection = { scene: 'east', entry: 'west gate', name: 'East block', poi: 'lab' };
  assert.equal(sceneTransfer({ connection }, 'west').href, '?scene=east&entry=west+gate&poi=lab');
  for (const scene of ['west', '..', 'https://other.example']) {
    assert.equal(sceneTransfer({ connection: { ...connection, scene } }, 'west'), null);
  }
});
