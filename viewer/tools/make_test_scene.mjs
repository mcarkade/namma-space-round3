// Generates public/scenes/test-house: a synthetic two-floor house that follows the
// scene data contract exactly (manifest.json, nav.bin, a splat file), plus index.json.
//
//   node tools/make_test_scene.mjs
//
// Layout (metres, +Y up, 0 yaw looks toward -Z):
//   ground floor: room A (spawn), room B with a pillar, a corridor joining them,
//                 and a straight staircase (3.05 m rise) running west alongside the corridor
//   first floor : one room over room A + the corridor, reached by the staircase
// The splats are generated FROM the nav grid, so walls appear exactly where the grid blocks you.
// The splat file is written in the COLMAP-style "Y down" frame that 3DGS trainers produce, and
// manifest.splatQuaternion = [1,0,0,0] rotates it upright: this exercises that code path too.
import { mkdirSync, writeFileSync, existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { NavGrid } from '../src/nav.js';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const outDir = join(root, 'public', 'scenes', 'test-house');
mkdirSync(outDir, { recursive: true });

/* ------------------------------------------------------------ nav grid */
const CELL = 0.05;
const X0 = -0.5;
const Z0 = -0.5;
const W = 260;
const D = 160;
const FLOOR1_Y = 3.05;
const STAIR_TOP_X = 7.0;
const STAIR_FOOT_X = 11.7;

const surf = Array.from({ length: W * D }, () => []); // heights (m) per cell, any order
const cx = (c) => X0 + (c + 0.5) * CELL;
const cz = (r) => Z0 + (r + 0.5) * CELL;
function paint(x0, x1, z0, z1, h) {
  for (let r = 0; r < D; r++) {
    for (let c = 0; c < W; c++) {
      const x = cx(c);
      const z = cz(r);
      if (x >= x0 && x < x1 && z >= z0 && z < z1) surf[r * W + c].push(typeof h === 'function' ? h(x, z) : h);
    }
  }
}
function erase(x0, x1, z0, z1) {
  for (let r = 0; r < D; r++) {
    for (let c = 0; c < W; c++) {
      const x = cx(c);
      const z = cz(r);
      if (x >= x0 && x < x1 && z >= z0 && z < z1) surf[r * W + c].length = 0;
    }
  }
}
const ramp = (x) => (x >= STAIR_FOOT_X ? 0 : FLOOR1_Y * (STAIR_FOOT_X - x) / (STAIR_FOOT_X - STAIR_TOP_X));

// ground floor
paint(0.3, 5.7, 0.3, 3.8, 0); // room A
paint(6.5, 11.9, 0.3, 3.8, 0); // room B
erase(8.9, 9.3, 1.8, 2.2); // pillar in B
paint(2.0, 3.0, 3.8, 4.3, 0); // door A
paint(7.0, 8.0, 3.8, 4.3, 0); // door B
paint(0.3, 12.2, 4.3, 5.5, 0); // corridor
paint(11.4, 12.2, 5.5, 5.7, 0); // turn into the stairs
paint(STAIR_TOP_X, 12.2, 5.7, 6.9, (x) => ramp(x)); // staircase
// first floor
paint(0.3, STAIR_TOP_X, 0.3, 6.9, FLOOR1_Y);

// A layer is not a floor: rank the surfaces at each cell, lowest first.
const L = Math.max(...surf.map((s) => s.length));
const navData = new Int16Array(W * D * L).fill(-32768);
for (let i = 0; i < W * D; i++) {
  surf[i].sort((a, b) => a - b).forEach((h, l) => (navData[l * W * D + i] = Math.round(h * 1000)));
}
const navMeta = { file: 'nav.bin', origin: [X0, Z0], cell: CELL, width: W, depth: D, layers: L };
const nav = new NavGrid(navMeta, navData);

/* ------------------------------------------------------------ self-check: the route is walkable */
{
  const route = [[2.5, 2.0], [2.5, 4.0], [2.5, 4.9], [11.9, 4.9], [11.9, 6.3], [7.2, 6.3], [5.0, 6.3], [3.0, 3.0]];
  let p = nav.place(2.5, 2.0, 0);
  let climbed = false;
  for (const [tx, tz] of route.slice(1)) {
    for (let i = 0; i < 4000; i++) {
      const dx = tx - p.x;
      const dz = tz - p.z;
      const d = Math.hypot(dx, dz);
      if (d < 0.05) break;
      const m = nav.move(p.x, p.y, p.z, (dx / d) * 0.03, (dz / d) * 0.03);
      if (m.blockedX && m.blockedZ) throw new Error(`fixture route blocked near (${p.x.toFixed(2)}, ${p.z.toFixed(2)}) y=${p.y.toFixed(2)} going to (${tx}, ${tz})`);
      p = m;
      if (p.y > 3) climbed = true;
    }
    const left = Math.hypot(tx - p.x, tz - p.z);
    if (left > 0.1) throw new Error(`fixture route stalled ${left.toFixed(2)} m short of (${tx}, ${tz}) at y=${p.y.toFixed(2)}`);
  }
  if (!climbed || Math.abs(p.y - FLOOR1_Y) > 0.01) throw new Error(`fixture route did not end on the first floor (y=${p.y})`);
}

/* ------------------------------------------------------------ splats, derived from the grid */
let seed = 1234;
const rnd = () => ((seed = (seed + 0x6d2b79f5) | 0), (Math.imul(seed ^ (seed >>> 15), 1 | seed) >>> 0) / 4294967296);
const splats = []; // {p:[x,y,z] world, s:[sx,sy,sz], c:[r,g,b], a}
const push = (p, s, c, a = 0.92) => {
  const n = 1 + (rnd() - 0.5) * 0.08;
  splats.push({ p, s, c: c.map((v) => Math.min(1, Math.max(0, v * n))), a });
};

function region(x, z, h) {
  if (h > 2.5 && x < STAIR_TOP_X) return 'upstairs';
  if (x >= STAIR_TOP_X && z > 5.6) return 'stairs';
  if (z > 4.2 && z < 5.6) return 'corridor';
  if (x < 6.1) return 'roomA';
  return 'roomB';
}
const PALETTE = {
  roomA: { floor: [0.74, 0.55, 0.38], wall: [0.9, 0.78, 0.6] },
  roomB: { floor: [0.42, 0.5, 0.58], wall: [0.62, 0.74, 0.82] },
  corridor: { floor: [0.78, 0.74, 0.66], wall: [0.86, 0.84, 0.8] },
  stairs: { floor: [0.6, 0.45, 0.32], wall: [0.82, 0.72, 0.76] },
  upstairs: { floor: [0.84, 0.7, 0.52], wall: [0.78, 0.86, 0.74] },
};
const dim = (c, k) => c.map((v) => v * k);

const at = (c, r) => (c >= 0 && c < W && r >= 0 && r < D ? surf[r * W + c] : []);
for (let r = 0; r < D; r++) {
  for (let c = 0; c < W; c++) {
    const hs = [...surf[r * W + c]].sort((a, b) => a - b);
    hs.forEach((h, l) => {
      const x = cx(c);
      const z = cz(r);
      const pal = PALETTE[region(x, z, h)];
      const ceilY = l + 1 < hs.length ? hs[l + 1] - 0.08 : h + 3.0;
      if (c % 2 === 0 && r % 2 === 0) {
        // floor: checker tiles, stair treads banded every 0.28 m
        const tile = (Math.floor(x / 0.5) + Math.floor(z / 0.5)) & 1;
        const tread = region(x, z, h) === 'stairs' ? (Math.floor(x / 0.28) & 1) * 0.12 : 0;
        push([x, h, z], [0.065, 0.006, 0.065], dim(pal.floor, (tile ? 1 : 0.9) + tread), 0.95);
        push([x, ceilY, z], [0.065, 0.006, 0.065], [0.93, 0.93, 0.9], 0.95);
      }
      // walls where the neighbour has no surface within walking height
      for (const [dc, dr] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
        const open = at(c + dc, r + dr).some((nh) => Math.abs(nh - h) <= 0.6);
        if (open) continue;
        const alongX = dr !== 0; // wall plane normal is z -> sample every 2nd column
        if ((alongX ? c : r) % 2 !== 0) continue;
        const wx = dc !== 0 ? x + (dc * CELL) / 2 : x;
        const wz = dr !== 0 ? z + (dr * CELL) / 2 : z;
        const thin = alongX ? [0.07, 0.07, 0.006] : [0.006, 0.07, 0.07];
        for (let y = h + 0.05; y < ceilY; y += 0.1) {
          const rel = y - h;
          const stripe = Math.floor((alongX ? wx : wz) / 1.0) & 1 ? 0.93 : 1;
          const band = rel < 0.14 ? 0.55 : rel > ceilY - h - 0.12 ? 1.04 : 1;
          push([wx, y, wz], thin, dim(pal.wall, stripe * band), 0.95);
        }
      }
    });
  }
}

/* ------------------------------------------------------------ write PLY (file frame: Y down, Z flipped) */
const header = [
  'ply', 'format binary_little_endian 1.0', `element vertex ${splats.length}`,
  ...['x', 'y', 'z', 'nx', 'ny', 'nz', 'f_dc_0', 'f_dc_1', 'f_dc_2', 'opacity', 'scale_0', 'scale_1', 'scale_2', 'rot_0', 'rot_1', 'rot_2', 'rot_3'].map((n) => `property float ${n}`),
  'end_header', '',
].join('\n');
const SH0 = 0.28209479177387814;
const rec = new Float32Array(17);
const body = Buffer.alloc(splats.length * rec.length * 4);
splats.forEach((s, i) => {
  rec.set([
    s.p[0], -s.p[1], -s.p[2], 0, 0, 0,
    (s.c[0] - 0.5) / SH0, (s.c[1] - 0.5) / SH0, (s.c[2] - 0.5) / SH0,
    Math.log(s.a / (1 - s.a)),
    Math.log(s.s[0]), Math.log(s.s[1]), Math.log(s.s[2]),
    1, 0, 0, 0,
  ]);
  Buffer.from(rec.buffer).copy(body, i * rec.length * 4);
});
writeFileSync(join(outDir, 'scene.ply'), Buffer.concat([Buffer.from(header, 'ascii'), body]));
writeFileSync(join(outDir, 'nav.bin'), Buffer.from(navData.buffer));

const manifest = {
  name: 'Test house',
  splat: 'scene.ply',
  splatQuaternion: [1, 0, 0, 0],
  units: 'metres',
  up: '+y',
  eyeHeight: 1.4,
  spawn: { position: [2.5, 0, 2.0], yaw: 0 },
  floors: [{ name: 'Ground floor', y: 0 }, { name: 'First floor', y: FLOOR1_Y }],
  nav: navMeta,
  bounds: { min: [X0, -0.1, Z0], max: [12.5, 6.2, 7.4] },
};
writeFileSync(join(outDir, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n');

// scenes/index.json: keep any scenes already listed, append ours if missing
const indexPath = join(root, 'public', 'scenes', 'index.json');
let index = [];
if (existsSync(indexPath)) {
  try {
    index = JSON.parse(readFileSync(indexPath, 'utf8'));
  } catch {
    index = [];
  }
}
if (!index.some((e) => e.id === 'test-house')) index.push({ id: 'test-house', name: manifest.name });
writeFileSync(indexPath, JSON.stringify(index, null, 2) + '\n');

console.log(`test-house: ${splats.length} splats (${((body.length + header.length) / 1e6).toFixed(1)} MB), nav ${W}x${D}x${L}, route check ok`);
