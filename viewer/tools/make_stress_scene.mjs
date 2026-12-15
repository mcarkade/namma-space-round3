// Builds a splat-count stress scene from the test house, for performance runs only:
//   node tools/make_stress_scene.mjs [copiesPerSplat=40]   -> public/scenes/stress/
// Every splat of test-house/scene.ply becomes N smaller, jittered splats (same nav, same manifest
// otherwise). It is NOT listed in index.json; open it with ?scene=stress. Delete public/scenes/stress
// afterwards (it is ~100+ MB).
import { readFileSync, writeFileSync, mkdirSync, copyFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..', 'public', 'scenes');
const src = join(root, 'test-house');
const dst = join(root, 'stress');
mkdirSync(dst, { recursive: true });
const copies = Number(process.argv[2] ?? 40);

const buf = readFileSync(join(src, 'scene.ply'));
const headerEnd = buf.indexOf('end_header\n') + 'end_header\n'.length;
const n = Number(/element vertex (\d+)/.exec(buf.subarray(0, headerEnd).toString('ascii'))[1]);
const f = new Float32Array(buf.buffer.slice(buf.byteOffset + headerEnd, buf.byteOffset + headerEnd + n * 68));

let seed = 99;
const rnd = () => ((seed = (seed + 0x6d2b79f5) | 0), (Math.imul(seed ^ (seed >>> 15), 1 | seed) >>> 0) / 4294967296);
const out = new Float32Array(n * copies * 17);
const shrink = Math.log(0.22);
let o = 0;
for (let i = 0; i < n; i++) {
  for (let k = 0; k < copies; k++) {
    out.set(f.subarray(i * 17, i * 17 + 17), o);
    out[o] += (rnd() - 0.5) * 0.1; // jitter within the original footprint
    out[o + 1] += (rnd() - 0.5) * 0.1;
    out[o + 2] += (rnd() - 0.5) * 0.1;
    out[o + 10] += shrink; // ln scales
    out[o + 11] += shrink;
    out[o + 12] += shrink;
    o += 17;
  }
}
const header = buf.subarray(0, headerEnd).toString('ascii').replace(/element vertex \d+/, `element vertex ${n * copies}`);
writeFileSync(join(dst, 'scene.ply'), Buffer.concat([Buffer.from(header, 'ascii'), Buffer.from(out.buffer)]));
copyFileSync(join(src, 'nav.bin'), join(dst, 'nav.bin'));
const m = JSON.parse(readFileSync(join(src, 'manifest.json'), 'utf8'));
m.name = `Stress (${((n * copies) / 1e6).toFixed(1)}M splats)`;
writeFileSync(join(dst, 'manifest.json'), JSON.stringify(m, null, 2) + '\n');
console.log(`stress: ${n * copies} splats, ${((header.length + out.byteLength) / 1e6).toFixed(0)} MB`);
