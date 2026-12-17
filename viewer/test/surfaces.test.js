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
  // Each patch is an opaque core plus a feathered border.
  assert.equal(scene.children.length, 4);
  const [core, edge, other] = scene.children;
  assert.equal(core.geometry, edge.geometry);
  assert.equal(core.material.map, other.material.map);
  assert(scene.children.every((m) => m.material.visible === false));
  requests[0].ready();
  assert(scene.children.every((m) => m.material.visible === true));
  assert.equal(core.material.map.colorSpace, SRGBColorSpace);
  assert.equal(core.material.depthWrite, true);
  assert.equal(edge.material.depthWrite, false);
  assert.equal(edge.material.transparent, true);
  // Splats write no depth and draw at renderOrder 0: both layers go first, so seats in front cover them.
  assert(core.renderOrder < edge.renderOrder && edge.renderOrder < 0);
  core.geometry.computeVertexNormals();
  assert.equal(core.geometry.attributes.normal.getY(0), 1);
  let freed = 0;
  for (const resource of [core.geometry, other.geometry, core.material, edge.material, texture]) {
    resource.addEventListener('dispose', () => freed++);
  }
  dispose();
  assert.equal(freed, 5);
  assert.equal(scene.children.length, 0);
});

test('a photo patch is opaque inside and fades out over its last 15 cm', () => {
  const scene = new Scene();
  addSurfaces(scene, { base: '.', surfaces: [{
    texture: 'a.jpg', corners: [[0, 0, 0], [3, 0, 0], [0, 0, 1.5], [3, 0, 1.5]], uv: [[0, 1], [1, 1], [0, 0], [1, 0]],
  }] }, { load: () => new Texture() });
  const [core, edge] = scene.children.map((m) => m.material.alphaMap.image);
  const at = (img, u, v) => img.data[(Math.floor(v * img.height) * img.width + Math.floor(u * img.width)) * 4];
  assert.equal(at(core, 0.5, 0.5), 255);
  assert.equal(at(edge, 0.5, 0.5), 0);
  assert.equal(at(core, 0.001, 0.5), 0);
  assert(at(edge, 0.001, 0.5) < 20);
  assert(at(edge, 0.03, 0.5) > 100); // 9 cm in from a 3 m edge: partly faded
});

test('a door or wall photo stays one opaque plane, so no outline is drawn over the wall splats', () => {
  const scene = new Scene();
  addSurfaces(scene, { base: '.', surfaces: [{
    texture: 'door.jpg', corners: [[1, 2, -6], [1, 2, -5], [1, 0, -6], [1, 0, -5]], uv: [[0, 1], [1, 1], [0, 0], [1, 0]],
  }] }, { load: () => new Texture() });
  assert.equal(scene.children.length, 1);
  assert.equal(scene.children[0].material.alphaMap, null);
  assert.equal(scene.children[0].material.transparent, false);
});
