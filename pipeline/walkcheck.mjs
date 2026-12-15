// Can a walker get everywhere on the map? Checks an exported scene with the viewer's own
// collision code (viewer/src/nav.js: body radius, step limits, sliding), not only cell by cell.
// Usage: node walkcheck.mjs <scene folder with manifest.json and nav.bin> [out.json]
//
// Two flood fills from the spawn point over cell centres:
//   cells:  neighbour cells whose heights are within the step limits (what the router uses);
//   walker: NavGrid.move one cell towards the neighbour must arrive in that cell on that surface.
// A "stuck spot" is a group of cells where the body fits (NavGrid.stand), that the cell fill
// reaches and the walker does not: something there stops a real walker. Cells near walls are
// not stuck spots, since the body does not fit there. On a floor level a stuck spot is a place a
// visitor cannot get to; between floors it is usually a raised false-floor patch that the cell
// fill climbs onto in small steps (and so the router may use) but a body cannot.
// Per floor: walkable, reached by the cell fill, of those where the body fits, reached by the walker.
// With tour.json: how much of the filmed path the walker reaches, and whether each stairs take can be
// walked end to end on its own stairs.
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const { NavGrid, NOT_WALKABLE } = await import(pathToFileURL(resolve(here, "../viewer/src/nav.js")).href);

const [dir, outFile] = process.argv.slice(2);
if (!dir) {
  console.error("Usage: node walkcheck.mjs <scene folder> [out.json]");
  process.exit(2);
}
const m = JSON.parse(readFileSync(resolve(dir, "manifest.json"), "utf8"));
const buf = readFileSync(resolve(dir, m.nav.file ?? "nav.bin"));
const data = new Int16Array(buf.buffer, buf.byteOffset, buf.length / 2);
const nav = new NavGrid(m.nav, data);
const { width: W, depth: D, layers: L, cell } = nav;
const S = W * D;
const at = (l, i) => data[l * S + i];
const layerOf = (i, y) => {
  for (let l = 0; l < L; l++) if (at(l, i) !== NOT_WALKABLE && Math.abs(at(l, i) / 1000 - y) < 1e-3) return l;
  return -1;
};

const [sx, sy, sz] = m.spawn.position;
const start = nav.place(sx, sz, sy);
if (!start) throw new Error("No place to stand at the spawn point");
const i0 = nav.row(start.z) * W + nav.col(start.x);
const l0 = layerOf(i0, start.y);

// lane: if given, the fill stays on plan cells marked in it.
function fill(step, seed = l0 * S + i0, lane = null) {
  const seen = new Uint8Array(L * S);
  const queue = [seed];
  seen[queue[0]] = 1;
  for (let q = 0; q < queue.length; q++) {
    const k = queue[q], l = Math.floor(k / S), i = k % S, r = Math.floor(i / W), c = i % W;
    const y = at(l, i) / 1000;
    for (const [dr, dc] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      const rr = r + dr, cc = c + dc;
      if (rr < 0 || rr >= D || cc < 0 || cc >= W || (lane && !lane[rr * W + cc])) continue;
      for (const l2 of step(r, c, y, rr, cc)) {
        const k2 = l2 * S + rr * W + cc;
        if (!seen[k2]) { seen[k2] = 1; queue.push(k2); }
      }
    }
  }
  return seen;
}

const t0 = Date.now();
const cells = fill((r, c, y, rr, cc) => {
  const out = [];
  for (let l = 0; l < L; l++) {
    const v = at(l, rr * W + cc);
    if (v === NOT_WALKABLE) continue;
    const d = v / 1000 - y;
    if (d <= nav.stepUp + 1e-4 && d >= -nav.stepDown - 1e-4) out.push(l);
  }
  return out;
});
const walkStep = (r, c, y, rr, cc) => {
  const x = nav.cellX(c), z = nav.cellZ(r);
  const p = nav.move(x, y, z, (cc - c) * cell, (rr - r) * cell);
  if (nav.col(p.x) !== cc || nav.row(p.z) !== rr) return [];
  const l = layerOf(rr * W + cc, p.y);
  return l < 0 ? [] : [l];
};
const walker = fill(walkStep);
const seconds = (Date.now() - t0) / 1000;

// Stuck spots: body fits, the cell fill reaches it, the walker does not. Grouped 8-connected in plan.
const fits = new Uint8Array(L * S);
const stuck = new Uint8Array(S);
const stuckY = new Float32Array(S);
for (let l = 0; l < L; l++) {
  for (let i = 0; i < S; i++) {
    const k = l * S + i;
    if (!cells[k]) continue;
    const r = Math.floor(i / W), c = i % W;
    if (nav.stand(nav.cellX(c), nav.cellZ(r), at(l, i) / 1000, 0, 0) === null) continue;
    fits[k] = 1;
    if (!walker[k]) { stuck[i] = 1; stuckY[i] = at(l, i) / 1000; }
  }
}
const spots = [];
const mark = new Uint8Array(S);
for (let i = 0; i < S; i++) {
  if (!stuck[i] || mark[i]) continue;
  const group = [i];
  mark[i] = 1;
  for (let g = 0; g < group.length; g++) {
    const r = Math.floor(group[g] / W), c = group[g] % W;
    for (let dr = -1; dr <= 1; dr++) for (let dc = -1; dc <= 1; dc++) {
      const rr = r + dr, cc = c + dc, j = rr * W + cc;
      if (rr >= 0 && rr < D && cc >= 0 && cc < W && stuck[j] && !mark[j]) { mark[j] = 1; group.push(j); }
    }
  }
  const xs = group.map((j) => nav.cellX(j % W)), zs = group.map((j) => nav.cellZ(Math.floor(j / W)));
  const ys = group.map((j) => stuckY[j]);
  const mean = (a) => a.reduce((s, v) => s + v, 0) / a.length;
  const y = mean(ys);
  const floor = m.floors.find((f) => Math.abs(f.y - y) < 0.15);
  spots.push({ x: +mean(xs).toFixed(2), z: +mean(zs).toFixed(2), y: +y.toFixed(2),
               m2: +(group.length * cell * cell).toFixed(3), on: floor ? floor.name : "between floors" });
}
spots.sort((a, b) => b.m2 - a.m2);

const area = (seen, y) => {
  let n = 0;
  for (let l = 0; l < L; l++) for (let i = 0; i < S; i++) {
    const v = at(l, i);
    if (v !== NOT_WALKABLE && Math.abs(v / 1000 - y) < 0.15 && (!seen || seen[l * S + i])) n++;
  }
  return +(n * cell * cell).toFixed(1);
};
// The filmed path (tour.json) is where people walked, so the walker must reach it: a point counts when a
// reached cell lies within PATH_REACH m in plan, 0.3-2.0 m below the camera (eye, chest or waist height).
const PATH_REACH = 0.7;
let tour = null;
try {
  tour = JSON.parse(readFileSync(resolve(dir, "tour.json"), "utf8"));
} catch {}

// A reached cell under a camera point (see above), or -1.
function under([x, y, z], seen) {
  const r = Math.ceil(PATH_REACH / cell), c0 = nav.col(x), r0 = nav.row(z);
  for (let rr = r0 - r; rr <= r0 + r; rr++) {
    for (let cc = c0 - r; cc <= c0 + r; cc++) {
      if (rr < 0 || rr >= D || cc < 0 || cc >= W) continue;
      if (Math.hypot(nav.cellX(cc) - x, nav.cellZ(rr) - z) > PATH_REACH) continue;
      for (let l = 0; l < L; l++) {
        const i = rr * W + cc, v = at(l, i);
        if (v !== NOT_WALKABLE && seen[l * S + i] && y - v / 1000 >= 0.3 && y - v / 1000 <= 2.0) return l * S + i;
      }
    }
  }
  return -1;
}

function pathReach() {
  if (!tour) return null;
  const missed = [];
  for (const [x, y, z] of tour.points) {
    if (under([x, y, z], walker) < 0) missed.push([x, y, z].map((v) => +v.toFixed(2)));
  }
  const n = tour.points.length;
  return { points: n, reached: n - missed.length, fraction: n ? +((n - missed.length) / n).toFixed(4) : 0,
           within_m: PATH_REACH, missed: missed.filter((_, k) => k % Math.max(1, Math.ceil(missed.length / 20)) === 0) };
}

// Each take that changes floor, walked on its own from its first point to its last, keeping within
// STAIRS_LANE m in plan of that take's path. The fill from the spawn cannot see a break in one of two
// staircases between the same floors: it reaches both ends of the broken one through the other.
const STAIRS_LANE = 1.5, STAIRS_RISE = 1.0;
function stairsTakes() {
  if (!tour?.takes) return null;
  const floorAt = (y) => m.floors.reduce((a, f) => (Math.abs(f.y - (y - m.eyeHeight)) < Math.abs(a.y - (y - m.eyeHeight)) ? f : a)).name;
  const out = [];
  tour.takes.forEach(([a, b], take) => {
    const pts = tour.points.slice(a, b + 1);
    const ys = pts.map((p) => p[1]);
    if (Math.max(...ys) - Math.min(...ys) < STAIRS_RISE) return;
    const lane = new Uint8Array(S);
    const r = Math.ceil(STAIRS_LANE / cell);
    for (const [x, , z] of pts) {
      const c0 = nav.col(x), r0 = nav.row(z);
      for (let rr = Math.max(0, r0 - r); rr <= Math.min(D - 1, r0 + r); rr++) {
        for (let cc = Math.max(0, c0 - r); cc <= Math.min(W - 1, c0 + r); cc++) {
          if (Math.hypot(nav.cellX(cc) - x, nav.cellZ(rr) - z) <= STAIRS_LANE) lane[rr * W + cc] = 1;
        }
      }
    }
    const seed = under(pts[0], walker);
    const walked = seed < 0 ? null : fill(walkStep, seed, lane);
    out.push({ take: take + 1, from: floorAt(pts[0][1]), to: floorAt(pts.at(-1)[1]),
               start: pts[0].slice(0, 3).map((v) => +v.toFixed(2)), end: pts.at(-1).slice(0, 3).map((v) => +v.toFixed(2)),
               connected: Boolean(walked) && under(pts.at(-1), walked) >= 0 });
  });
  return out;
}

const report = {
  scene: m.name, body_radius_m: nav.radius, step_up_m: nav.stepUp, step_down_m: nav.stepDown,
  spawn: [start.x, start.y, start.z].map((v) => +v.toFixed(3)),
  filmed_path: pathReach(),
  stairs_takes: stairsTakes(),
  floors: m.floors.map((f) => ({ name: f.name, y: f.y, walkable_m2: area(null, f.y),
                                 cells_reach_m2: area(cells, f.y), body_fits_m2: area(fits, f.y),
                                 walker_reach_m2: area(walker, f.y) })),
  stuck_on_floors_m2: +spots.filter((s) => s.on !== "between floors").reduce((t, v) => t + v.m2, 0).toFixed(2),
  stuck_between_floors_m2: +spots.filter((s) => s.on === "between floors").reduce((t, v) => t + v.m2, 0).toFixed(2),
  stuck_spots: spots.filter((s) => s.m2 >= 0.01).slice(0, 20),
  seconds,
};
const text = JSON.stringify(report, null, 2);
if (outFile) {
  writeFileSync(outFile, text + "\n");
  // Plan-view map for a picture: 1 walkable, 2 cell fill only, 3 walker reaches, 4 stuck spot.
  const map = new Uint8Array(S);
  for (let l = 0; l < L; l++) for (let i = 0; i < S; i++) {
    const k = l * S + i;
    if (at(l, i) === NOT_WALKABLE) continue;
    map[i] = Math.max(map[i], walker[k] ? 3 : cells[k] ? 2 : 1);
  }
  for (let i = 0; i < S; i++) if (stuck[i]) map[i] = 4;
  writeFileSync(outFile.replace(/\.json$/, "") + "_map.bin", map);
}
console.log(text);
