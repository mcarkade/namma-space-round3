import test from 'node:test';
import assert from 'node:assert/strict';
import { Scene, Texture, SRGBColorSpace } from 'three';
import { addSurfaces } from '../src/surfaces.js';

test('surveyed planes share one texture, wait for it and release it when leaving', () => {
  const scene = new Scene();
  const patch = {
    texture: 'carpet.jpg',
    corners: [[0, 0, 0], [1, 0, 0], [0, 0, 1], [1, 0, 1]],
    uv: [[0, 1], [1, 1], [0, 0], [1, 0]],
  };
  const texture = new Texture();
  const requests = [];
  const loader = { load(url, ready) { requests.push({ url, ready }); return texture; } };
  const dispose = addSurfaces(scene, { base: './hall', surfaces: [
    patch, { ...patch, corners: patch.corners.map(([x, y, z]) => [x + 1, y, z]) },
    { ...patch, texture: '../other.jpg' }, { ...patch, uv: [] }, null,
  ] }, loader);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, './hall/carpet.jpg');
  assert.equal(scene.children.length, 2);
  const [a, b] = scene.children;
  assert.equal(a.material, b.material);
  assert.equal(a.material.visible, false);
  requests[0].ready();
  assert.equal(b.material.visible, true);
  assert.equal(b.material.map.colorSpace, SRGBColorSpace);
  assert.equal(b.material.depthWrite, true);
  a.geometry.computeVertexNormals();
  assert.equal(a.geometry.attributes.normal.getY(0), 1);
  let freed = 0;
  for (const resource of [a.geometry, b.geometry, a.material, texture]) {
    resource.addEventListener('dispose', () => freed++);
  }
  dispose();
  assert.equal(freed, 4);
  assert.equal(scene.children.length, 0);
});
