import * as THREE from 'three';

const matrix = (v, n) => Array.isArray(v) && v.length === 4 &&
  v.every((row) => Array.isArray(row) && row.length === n && row.every(Number.isFinite));

const FEATHER = 0.15; // m: each patch fades into the splats over this much of every edge
const MASK = 256; // px
const CEILING = 1.8; // m: a horizontal patch above this is a ceiling

/**
 * Draw measured photo planes. The opaque core is drawn before the translucent splats and hides what is
 * behind it; the feathered border writes no depth, so the photo fades out instead of ending in a hard edge.
 * Splats write no depth, so anything drawn after them shows through them. Walkability comes from the grid alone.
 */
export function addSurfaces(scene, { base, surfaces = [] }, loader = new THREE.TextureLoader()) {
  const textures = new Map(); // image -> { texture, loaded, materials waiting for it }
  const patches = [];
  for (const p of surfaces) {
    if (!p || !matrix(p.corners, 3) || !matrix(p.uv, 2) ||
        typeof p.texture !== 'string' || !/^[\w-]+\.(?:jpe?g|webp|png)$/i.test(p.texture)) continue;
    if (!textures.has(p.texture)) {
      const entry = { texture: null, loaded: false, materials: [] };
      // An unloaded or missing image must never turn into a white rectangle.
      entry.texture = loader.load(`${base}/${p.texture}`, () => {
        entry.loaded = true;
        entry.materials.forEach((m) => { m.visible = true; });
      });
      entry.texture.colorSpace = THREE.SRGBColorSpace;
      entry.texture.anisotropy = 4;
      textures.set(p.texture, entry);
    }
    const entry = textures.get(p.texture);
    const [c0, c1, c2] = p.corners.map((c) => new THREE.Vector3(...c));
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(p.corners.flat(), 3));
    geo.setAttribute('uv', new THREE.Float32BufferAttribute(p.uv.flat(), 2));
    geo.setIndex([0, 2, 1, 1, 2, 3]);
    const normal = new THREE.Vector3().subVectors(c1, c0).cross(new THREE.Vector3().subVectors(c2, c0)).normalize();
    // Only floors and ceilings fade. A door or wall photo sits just behind the wall's own splats, so a border
    // blended over them would draw the photo's outline on the wall.
    const layers = [[new THREE.MeshBasicMaterial({ map: entry.texture }), -10]];
    if (Math.abs(normal.y) > 0.7) {
      const { core, edge } = edgeMasks(c0.distanceTo(c1), c0.distanceTo(c2));
      layers[0][0].alphaMap = core;
      layers[0][0].alphaTest = 0.5;
      layers.push([
        // A ceiling border blends over the splats and hides their broken edges; nothing stands in front of a
        // ceiling. A floor border goes before the splats, or it would show through seats and desks.
        new THREE.MeshBasicMaterial({ map: entry.texture, alphaMap: edge, transparent: true, depthWrite: false }),
        (c0.y + c1.y + c2.y) / 3 > CEILING ? 1000 : -9,
      ]);
    }
    for (const [material, order] of layers) {
      material.visible = entry.loaded;
      entry.materials.push(material);
      const mesh = new THREE.Mesh(geo, material);
      mesh.renderOrder = order;
      scene.add(mesh);
      patches.push(mesh);
    }
  }
  return () => {
    const geometries = new Set();
    for (const patch of patches) {
      scene.remove(patch);
      geometries.add(patch.geometry);
      patch.material.alphaMap?.dispose();
      patch.material.dispose();
    }
    geometries.forEach((g) => g.dispose());
    for (const { texture } of textures.values()) texture.dispose();
  };
}

/** Masks for a w x h metre patch: `core` is 1 where fully opaque, `edge` is the easing border and 0 elsewhere. */
function edgeMasks(w, h) {
  const ease = (d, len) => {
    const t = Math.min(1, (d * len) / Math.min(FEATHER, len / 3));
    return t * t * (3 - 2 * t);
  };
  const make = (pick) => {
    const data = new Uint8Array(MASK * MASK * 4);
    for (let j = 0; j < MASK; j++) {
      for (let i = 0; i < MASK; i++) {
        const u = (i + 0.5) / MASK, v = (j + 0.5) / MASK;
        const a = Math.round(255 * pick(ease(Math.min(u, 1 - u), w) * ease(Math.min(v, 1 - v), h)));
        const k = (j * MASK + i) * 4;
        data[k] = data[k + 1] = data[k + 2] = a;
        data[k + 3] = 255;
      }
    }
    const tex = new THREE.DataTexture(data, MASK, MASK);
    tex.needsUpdate = true;
    // Nearest sampling keeps the core and the border meeting on the same texel edge: no gap, no overlap.
    tex.magFilter = tex.minFilter = THREE.NearestFilter;
    tex.generateMipmaps = false;
    return tex;
  };
  return { core: make((a) => (a >= 0.999 ? 1 : 0)), edge: make((a) => (a >= 0.999 ? 0 : a)) };
}
