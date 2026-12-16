import * as THREE from 'three';

const matrix = (v, n) => Array.isArray(v) && v.length === 4 &&
  v.every((row) => Array.isArray(row) && row.length === n && row.every(Number.isFinite));

/** Draw measured planes before the translucent splats. Walkability comes from the grid alone. */
export function addSurfaces(scene, { base, surfaces = [] }, loader = new THREE.TextureLoader()) {
  const materials = new Map();
  const patches = [];
  for (const p of surfaces) {
    if (!p || !matrix(p.corners, 3) || !matrix(p.uv, 2) ||
        typeof p.texture !== 'string' || !/^[\w-]+\.(?:jpe?g|webp|png)$/i.test(p.texture)) continue;
    if (!materials.has(p.texture)) {
      // An unloaded or missing image must never turn into a white rectangle.
      const material = new THREE.MeshBasicMaterial({ visible: false });
      const texture = loader.load(`${base}/${p.texture}`, () => { material.visible = true; });
      texture.colorSpace = THREE.SRGBColorSpace;
      texture.anisotropy = 4;
      material.map = texture;
      materials.set(p.texture, material);
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(p.corners.flat(), 3));
    geo.setAttribute('uv', new THREE.Float32BufferAttribute(p.uv.flat(), 2));
    geo.setIndex([0, 2, 1, 1, 2, 3]);
    const mesh = new THREE.Mesh(geo, materials.get(p.texture));
    mesh.renderOrder = -10;
    scene.add(mesh);
    patches.push(mesh);
  }
  return () => {
    for (const patch of patches) {
      scene.remove(patch);
      patch.geometry.dispose();
    }
    for (const material of materials.values()) {
      material.map.dispose();
      material.dispose();
    }
  };
}
