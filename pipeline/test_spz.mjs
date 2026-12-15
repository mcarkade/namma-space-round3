// Real Spark encoder checks. Run: node --test pipeline/test_spz.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, writeFileSync, rmSync, mkdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { gunzipSync } from 'node:zlib';

const encoder = fileURLToPath(new URL('./spz.mjs', import.meta.url));
const scratch = fileURLToPath(new URL('../../work/scratch/', import.meta.url));
mkdirSync(scratch, { recursive: true });

test('empty clipping result fails without replacing an existing scene', () => {
  const dir = mkdtempSync(join(scratch, 'spz-visibility-'));
  try {
    const names = ['x','y','z','nx','ny','nz',
      ...Array.from({length:3},(_,i)=>`f_dc_${i}`),
      ...Array.from({length:45},(_,i)=>`f_rest_${i}`), 'opacity',
      ...Array.from({length:3},(_,i)=>`scale_${i}`),
      ...Array.from({length:4},(_,i)=>`rot_${i}`)];
    const values = names.map(name => name === 'x' ? 100 : name === 'z' ? 2 :
      name === 'opacity' ? 8 : name.startsWith('scale_') ? -3 : name === 'rot_0' ? 1 : 0);
    const ply = join(dir,'input.ply'), out = join(dir,'scene.spz');
    const header = Buffer.from(['ply','format binary_little_endian 1.0','element vertex 1',
      ...names.map(n=>`property float ${n}`),'end_header',''].join('\n'));
    const row = Buffer.alloc(values.length*4);
    values.forEach((v,i)=>row.writeFloatLE(v,i*4));
    writeFileSync(ply,Buffer.concat([header,row]));
    const encode = (...args) => spawnSync(process.execPath,[encoder,ply,out,'3',...args],{encoding:'utf8'});
    const initial = encode();
    assert.equal(initial.status,0,initial.stderr);
    const good = readFileSync(out);
    assert.equal(gunzipSync(good).readUInt32LE(8),1);
    const empty = encode('-1,-1,-1,1,1,1');
    assert.notEqual(empty.status,0,'An empty SPZ was reported as a successful export');
    assert.match(empty.stderr,/empty|zero|no splats/i);
    assert.deepEqual(readFileSync(out),good,'An empty result overwrote the previous scene');
  } finally { rmSync(dir,{recursive:true,force:true}); }
});
