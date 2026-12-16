import { existsSync, readFileSync, statSync } from 'node:fs';
import { basename, resolve } from 'node:path';
import { NavGrid } from '../src/nav.js';
import { doorDirectory, sceneTransfer } from '../src/transfers.js';
import { PoiStore, doorChecked, placePhoto, walkablePin } from '../src/pois.js';
import { readPlanFit } from '../src/plan-fit.js';
import { Router } from '../src/route.js';

function checkPath(nav, points) {
  let height = points[0][1];
  for (let i = 1; i < points.length; i++) {
    const [x, , z] = points[i - 1];
    const [endX, endY, endZ] = points[i];
    const dx = endX - x, dz = endZ - z;
    const steps = Math.max(1, Math.ceil(Math.hypot(dx, dz) / (nav.cell / 8)));
    for (let step = 1; step <= steps; step++) {
      const at = step / steps;
      const px = x + dx * at, pz = z + dz * at;
      height = nav.stand(px, pz, height);
      if (height === null) return { segment: i, x: px, z: pz, reason: 'blocked by the walkable map' };
    }
    if (height !== endY) return { segment: i, x: endX, z: endZ, height, endY, reason: 'wrong surface height' };
  }
  return null;
}

const [scene] = process.argv.slice(2);
if (!scene) {
  console.error('Usage: node tools/check_routes.mjs <scene folder>');
  process.exit(2);
}

try {
  const read = (file) => readFileSync(resolve(scene, file));
  const manifest = JSON.parse(read('manifest.json'));
  const bytes = read(manifest.nav.file);
  const nav = new NavGrid(manifest.nav, new Int16Array(bytes.buffer, bytes.byteOffset, bytes.length / 2));
  const pois = new PoiStore(manifest.name, [], () => null);
  pois.import(read('pois.json'));
  const placed = pois.list().filter((poi) => poi.position);
  if (placed.length < 2) throw new Error('Place at least two destinations before checking routes.');

  const lifts = new Map();
  const doors = [];
  for (const poi of placed) {
    if (poi.entryYaw != null && !Number.isFinite(poi.entryYaw)) throw new Error(`Invalid entry heading at "${poi.name}".`);
    if (poi.photo != null && (!placePhoto('scene', poi.photo) || !statSync(resolve(scene, 'photos', poi.photo)).size)) {
      throw new Error(`Check the photo for "${poi.name}".`);
    }
    if (poi.connection != null) {
      const c = poi.connection;
      if (!sceneTransfer(poi, basename(resolve(scene)))) throw new Error(`Invalid connection at "${poi.name}".`);
      const list = JSON.parse(readFileSync(resolve(scene, '..', 'index.json')));
      if (!list.some((s) => s.id === c.scene)) throw new Error(`Missing linked scene "${c.scene}".`);
      const other = JSON.parse(readFileSync(resolve(scene, '..', c.scene, 'pois.json')));
      for (const id of [c.entry, c.poi].filter(Boolean)) {
        if (!other.some((p) => p.id === id && p.position)) throw new Error(`Missing "${id}" in "${c.scene}".`);
      }
      if (c.action) {
        const target = (file) => readFileSync(resolve(scene, '..', c.scene, file));
        const { floors, nav: grid } = JSON.parse(target('manifest.json'));
        const buffer = target(grid.file);
        const otherNav = new NavGrid(grid, new Int16Array(buffer.buffer, buffer.byteOffset, buffer.length / 2));
        const door = doorDirectory(poi, { places: other, nav: otherNav, floors });
        if (!door) throw new Error(`Check the receiving entrance and destination for "${poi.name}" in "${c.scene}".`);
        const otherRouter = new Router(otherNav, floors);
        const entry = other.find((p) => p.id === c.entry);
        for (const goal of door.goals) {
          const leg = otherRouter.find(entry.position, goal.position);
          if (!leg.exact || checkPath(otherNav, leg.points)) {
            throw new Error(`No clear path from "${entry.name}" to "${goal.name}" in "${c.scene}".`);
          }
        }
        doors.push({ from: poi.id, scene: c.scene, entry: c.entry, destinations: door.goals.length });
      }
    }
    if (poi.lift != null) {
      const key = typeof poi.lift === 'string' && poi.lift.trim();
      if (!key) throw new Error(`Missing lift ID at "${poi.name}".`);
      if (!lifts.has(key)) lifts.set(key, new Set());
      const stops = lifts.get(key);
      if (stops.has(poi.floor)) throw new Error(`Duplicate stop for "${key}" on floor ${poi.floor}.`);
      stops.add(poi.floor);
    }
    if (!walkablePin(nav, manifest.floors, poi)) {
      throw new Error(`Place "${poi.name}" on a walkable surface on its stated floor.`);
    }
  }

  for (const [id, stops] of lifts) {
    if (stops.size < 2) throw new Error(`Only one stop for lift "${id}". Check its ID on the other floors.`);
  }

  const router = new Router(nav, manifest.floors);
  const fit = existsSync(resolve(scene, 'plan_fit.json')) ? readPlanFit(JSON.parse(read('plan_fit.json')), manifest.floors) : new Map();
  const flagged = new Set([...fit.values()].flatMap((floor) => floor.checks));
  const report = {
    scene: manifest.name,
    doorsToCheck: placed.filter((p) => (p.capture_mark || flagged.has(p.id)) && !doorChecked(p))
      .map((p) => ({ id: p.id, name: p.name, floor: manifest.floors[p.floor].name })),
    placedPois: placed.length,
    ...(doors.length ? { doors } : {}),
    pairs: placed.length * (placed.length - 1),
    crossFloorPairs: 0,
    reached: 0,
    blockedRoutes: 0,
    failures: [],
    examples: { detours: [], crossFloor: null },
  };
  const detours = new Map();
  const example = (from, to, route) => ({
    from: from.name, fromFloor: manifest.floors[from.floor].name,
    to: to.name, toFloor: manifest.floors[to.floor].name, metres: route.length,
  });
  for (const from of placed) {
    for (const to of placed) {
      if (from === to) continue;
      if (from.floor !== to.floor) report.crossFloorPairs++;
      const route = router.find(from.position, to.position);
      const failure = checkPath(nav, route.points);
      if (failure) report.blockedRoutes++;
      if (!route.exact || failure) {
        report.failures.push({ from: from.id, to: to.id, ...(failure ?? { reason: 'destination unreachable' }) });
        continue;
      }
      report.reached++;
      if (from.floor !== to.floor) {
        if (!report.examples.crossFloor || route.length < report.examples.crossFloor.metres) {
          report.examples.crossFloor = example(from, to, route);
        }
      } else if (route.floors.length === 1) {
        // A bend alone need not be a detour. Check that a straight walk really is blocked.
        const direct = Math.hypot(...from.position.map((v, i) => v - to.position[i]));
        const extra = route.length - direct;
        if (extra <= (detours.get(from.floor)?.extraMetres ?? 0)) continue;
        const hit = checkPath(nav, [from.position, to.position]);
        if (hit) detours.set(from.floor, { ...example(from, to, route), extraMetres: extra, straightWalk: hit });
      }
    }
  }
  report.examples.detours = [...detours.values()];
  console.log(JSON.stringify(report, null, 2));
  if (report.failures.length) process.exitCode = 1;
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
