import * as THREE from 'three';
import { NOT_WALKABLE } from './nav.js';

// A tint over the whole walkable floor. By default it shows while the walker moves, so standing still shows
// the clean capture; the visitor can keep it always on or off, and hold B to see it at any time.
// Built once per scene from the nav grid. Splats write no depth, so walls from the same grid
// are drawn into the depth buffer only, and they hide the floor behind them pixel by pixel.
const EDGE = 0.2; // m over which the tint fades toward the edge of the walkable floor
const OPACITY = 0.45;
const LINE = 0.75; // opacity of the brighter line along the edge of the walkable floor
const FADE_IN = 0.3; // s
const FADE_OUT = 0.6; // s
const WALL_HEIGHT = 2.6; // m above the floor
const MOVING = 0.15; // m/s of actual travel that counts as walking

/**
 * Cells that hide what is behind them: unwalkable cells joined to the edge of the grid, which are walls
 * and rooms nobody filmed. Unwalkable islands inside the floor (a counter, a bin, a pillar) are left
 * out, since you can see the floor beyond most of them.
 */
function wallMask(nav) {
  const { width: W, depth: D } = nav;
  const open = new Uint8Array(W * D), wall = new Uint8Array(W * D), stack = [];
  for (let r = 0; r < D; r++) for (let c = 0; c < W; c++) {
    for (let l = 0; l < nav.layers; l++) if (nav.heightAtCell(l, c, r) !== null) { open[r * W + c] = 1; break; }
  }
  const visit = (k) => { if (!open[k] && !wall[k]) { wall[k] = 1; stack.push(k); } };
  for (let c = 0; c < W; c++) { visit(c); visit((D - 1) * W + c); }
  for (let r = 0; r < D; r++) { visit(r * W); visit(r * W + W - 1); }
  while (stack.length) {
    const k = stack.pop(), c = k % W;
    if (c > 0) visit(k - 1);
    if (c < W - 1) visit(k + 1);
    if (k >= W) visit(k - W);
    if (k < (D - 1) * W) visit(k + W);
  }
  return wall;
}

/** Distance (m) from each walkable cell to the nearest unwalkable one, capped at `cap`, as 0..255. */
function edgeField(nav, cap) {
  const { width: W, depth: D, cell } = nav, n = W * D, d = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    let open = false;
    for (let l = 0; l < nav.layers && !open; l++) open = nav.data[l * n + i] !== NOT_WALKABLE;
    d[i] = open ? Infinity : 0;
  }
  const diag = Math.SQRT2 * cell;
  const relax = (i, j, w) => { if (d[j] + w < d[i]) d[i] = d[j] + w; };
  for (let r = 0; r < D; r++) for (let c = 0; c < W; c++) {
    const i = r * W + c;
    if (c === 0 || r === 0 || c === W - 1 || r === D - 1) d[i] = Math.min(d[i], 0.5 * cell);
    if (c > 0) relax(i, i - 1, cell);
    if (r > 0) {
      relax(i, i - W, cell);
      if (c > 0) relax(i, i - W - 1, diag);
      if (c < W - 1) relax(i, i - W + 1, diag);
    }
  }
  for (let r = D - 1; r >= 0; r--) for (let c = W - 1; c >= 0; c--) {
    const i = r * W + c;
    if (c < W - 1) relax(i, i + 1, cell);
    if (r < D - 1) {
      relax(i, i + W, cell);
      if (c < W - 1) relax(i, i + W + 1, diag);
      if (c > 0) relax(i, i + W - 1, diag);
    }
  }
  // A walkable cell's centre is half a cell from the edge of its unwalkable neighbour.
  return Uint8Array.from(d, (v) => v === 0 ? 0 : Math.round(255 * Math.min(1, (v - 0.5 * cell) / cap)));
}

export class FloorTint {
  constructor(nav) {
    this.nav = nav;
    this.level = 0;
    this.overlay = new THREE.Scene();
    this.field = new THREE.DataTexture(edgeField(nav, EDGE), nav.width, nav.depth, THREE.RedFormat, THREE.UnsignedByteType);
    this.field.magFilter = this.field.minFilter = THREE.LinearFilter;
    this.field.unpackAlignment = 1; // one byte per cell, and the grid width need not be a multiple of 4
    this.field.needsUpdate = true;
    const occluders = new THREE.Mesh(occluderGeometry(nav, wallMask(nav)), new THREE.MeshBasicMaterial({ colorWrite: false, side: THREE.DoubleSide }));
    const floor = floorGeometry(nav);
    const slabs = new THREE.Mesh(floor, occluders.material); // floors hide the floors below them
    slabs.position.y = -0.08;
    this.mesh = new THREE.Mesh(floor, new THREE.ShaderMaterial({
      uniforms: {
        field: { value: this.field },
        origin: { value: new THREE.Vector2(nav.x0, nav.z0) },
        size: { value: new THREE.Vector2(nav.width * nav.cell, nav.depth * nav.cell) },
        color: { value: new THREE.Color(0x5ce8dc) },
        opacity: { value: 0 },
        line: { value: 0 },
      },
      vertexShader: `
        uniform vec2 origin, size;
        varying vec2 vUv;
        void main() {
          vUv = (position.xz - origin) / size;
          gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
        }`,
      fragmentShader: `
        uniform sampler2D field;
        uniform vec3 color;
        uniform float opacity, line;
        varying vec2 vUv;
        void main() {
          float f = texture2D(field, vUv).r;
          float edge = smoothstep(0.02, 0.12, f) * (1.0 - smoothstep(0.3, 0.55, f));
          float a = max(smoothstep(0.0, 1.0, f) * opacity, edge * line);
          if (a < 0.002) discard;
          gl_FragColor = vec4(color, a);
          #include <colorspace_fragment>
        }`,
      depthWrite: false, transparent: true,
    }));
    this.mesh.renderOrder = 1;
    this.mesh.visible = false;
    this.overlay.add(occluders, slabs, this.mesh);
  }

  /**
   * @param {'moving' | 'always' | 'off'} mode  'moving': fade in while the walker travels, out when they stop
   * @param {boolean} active  false hides the tint at once (menus, map, tour)
   */
  fade(dt, speed, mode, active) {
    const step = Math.min(Math.max(dt, 0), 0.1);
    if (!active) this.level = 0;
    else if (mode === 'always' || (mode === 'moving' && speed > MOVING)) this.level = Math.min(1, this.level + step / FADE_IN);
    else this.level = Math.max(0, this.level - step / FADE_OUT);
    const t = this.level;
    const k = t * t * (3 - 2 * t);
    this.mesh.material.uniforms.opacity.value = OPACITY * k;
    this.mesh.material.uniforms.line.value = LINE * k;
    this.mesh.visible = t > 0;
  }

  /** Draw over the finished splat frame: fresh depth, then the occluders and the tint. */
  render(renderer, camera) {
    if (!this.mesh.visible) return;
    const clear = renderer.autoClear;
    renderer.autoClear = false;
    renderer.clearDepth();
    renderer.render(this.overlay, camera);
    renderer.autoClear = clear;
  }

  dispose() {
    for (const m of this.overlay.children) {
      m.geometry.dispose();
      m.material.dispose();
    }
    this.field.dispose();
  }
}

/** One quad per run of equal-height cells along each grid row, per layer, just above the floor. */
function floorGeometry(nav) {
  const { width: W, depth: D, cell } = nav, out = [];
  for (let l = 0; l < nav.layers; l++) {
    for (let r = 0; r < D; r++) {
      let c = 0;
      while (c < W) {
        const h = nav.heightAtCell(l, c, r);
        if (h === null) { c++; continue; }
        let e = c + 1;
        while (e < W && nav.heightAtCell(l, e, r) !== null && Math.abs(nav.heightAtCell(l, e, r) - h) < 0.005) e++;
        const x0 = nav.x0 + c * cell, x1 = nav.x0 + e * cell, z0 = nav.z0 + r * cell, z1 = z0 + cell, y = h + 0.03;
        out.push(x0, y, z0, x1, y, z1, x1, y, z0, x0, y, z0, x0, y, z1, x1, y, z1); // facing up
        c = e;
      }
    }
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(out, 3));
  return g;
}

/** Line segments along the foot of every wall on the floor at height `y`, for lining AR up with real walls. */
export function wallLines(nav, y) {
  const { width: W, depth: D, cell } = nav, wall = wallMask(nav), out = [];
  for (let l = 0; l < nav.layers; l++) {
    for (let r = 0; r < D; r++) {
      for (let c = 0; c < W; c++) {
        const h = nav.heightAtCell(l, c, r);
        if (h === null || Math.abs(h - y) > 0.6) continue;
        const x0 = nav.x0 + c * cell, z0 = nav.z0 + r * cell, x1 = x0 + cell, z1 = z0 + cell, f = h + 0.02;
        for (const [dc, dr, xa, za, xb, zb] of [[-1, 0, x0, z0, x0, z1], [1, 0, x1, z0, x1, z1], [0, -1, x0, z0, x1, z0], [0, 1, x0, z1, x1, z1]]) {
          const nc = c + dc, nr = r + dr;
          if (nav.probeCell(nc, nr, h, 0.5, 0.5) !== null) continue;
          if (nc >= 0 && nr >= 0 && nc < W && nr < D && !wall[nr * W + nc]) continue;
          out.push(xa, f, za, xb, f, zb);
        }
      }
    }
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(out, 3));
  return g;
}

/**
 * Vertical quads where the floor meets a wall or an unfilmed room. Islands inside the floor, such as
 * counters or holes left by the capture, hide nothing: a tall false wall in an open lobby cuts the tint.
 */
function occluderGeometry(nav, wall) {
  const { width: W, depth: D, cell } = nav, out = [];
  const quad = (xa, za, xb, zb, y0, y1) => out.push(xa, y0, za, xb, y0, zb, xb, y1, zb, xa, y0, za, xb, y1, zb, xa, y1, za);
  for (let l = 0; l < nav.layers; l++) {
    for (let r = 0; r < D; r++) {
      for (let c = 0; c < W; c++) {
        const h = nav.heightAtCell(l, c, r);
        if (h === null) continue;
        const x0 = nav.x0 + c * cell, z0 = nav.z0 + r * cell, x1 = x0 + cell, z1 = z0 + cell;
        for (const [dc, dr, xa, za, xb, zb] of [[-1, 0, x0, z0, x0, z1], [1, 0, x1, z0, x1, z1], [0, -1, x0, z0, x1, z0], [0, 1, x0, z1, x1, z1]]) {
          const nc = c + dc, nr = r + dr;
          if (nav.probeCell(nc, nr, h, 0.5, 0.5) !== null) continue;
          if (nc >= 0 && nr >= 0 && nc < W && nr < D && !wall[nr * W + nc]) continue;
          quad(xa, za, xb, zb, h - 0.05, h + WALL_HEIGHT);
        }
      }
    }
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(out, 3));
  return g;
}
