// Pure navigation over the layered walkable-height grid.
// No three.js, no DOM: everything here is unit-tested with `node --test`.
//
// Grid contract (see the manifest "nav" block):
//   index = layer * (depth * width) + row * width + col
//   cell centre: x = x0 + (col + 0.5) * cell, z = z0 + (row + 0.5) * cell
//   value: walkable floor height in millimetres (world Y), -32768 = not walkable
// A layer is NOT a floor: it only separates surfaces that overlap in plan view.

export const NOT_WALKABLE = -32768;
export const STEP_UP = 0.3; // metres the foot may rise per move
// The same as STEP_UP: a walker who could drop further than it can climb gets trapped in any dip
// (shiny floors often reconstruct a little low) with no way back out.
export const STEP_DOWN = 0.3; // metres the foot may drop per move
export const BODY_RADIUS = 0.11;
// Cells within this height of the feet are not walls for the body disc, so the edge of a stair
// tread or a ledge beside the walker does not pin it in place.
export const BODY_STEP = 0.5;
const SUBSTEP = 0.04; // max travel per collision test, so fast frames cannot tunnel
const EPS = 1e-4;

export class NavGrid {
  /**
   * @param {{origin:[number,number], cell:number, width:number, depth:number, layers:number}} meta
   * @param {Int16Array} data
   */
  constructor(meta, data, opts = {}) {
    const { origin, cell, width, depth, layers } = meta ?? {};
    if (!Array.isArray(origin) || !(cell > 0) || !(width > 0) || !(depth > 0) || !(layers > 0)) {
      throw new Error('Invalid nav metadata');
    }
    if (data.length !== width * depth * layers) {
      throw new Error(`nav data size mismatch: expected ${width * depth * layers} cells, got ${data.length}`);
    }
    this.x0 = origin[0];
    this.z0 = origin[1];
    this.cell = cell;
    this.width = width;
    this.depth = depth;
    this.layers = layers;
    this.data = data;
    this.radius = opts.radius ?? BODY_RADIUS;
    this.stepUp = opts.stepUp ?? STEP_UP;
    this.stepDown = opts.stepDown ?? STEP_DOWN;
  }

  col(x) {
    return Math.floor((x - this.x0) / this.cell);
  }
  row(z) {
    return Math.floor((z - this.z0) / this.cell);
  }
  cellX(col) {
    return this.x0 + (col + 0.5) * this.cell;
  }
  cellZ(row) {
    return this.z0 + (row + 0.5) * this.cell;
  }

  /** Walkable height (m) of one layer at one cell, or null. */
  heightAtCell(layer, col, row) {
    if (!(col >= 0 && col < this.width && row >= 0 && row < this.depth)) return null;
    const v = this.data[layer * this.depth * this.width + row * this.width + col];
    return v === NOT_WALKABLE ? null : v / 1000;
  }

  /** Every layer's height at a world position (null where not walkable). For debug and UI. */
  surfacesAt(x, z) {
    const c = this.col(x);
    const r = this.row(z);
    const out = [];
    for (let l = 0; l < this.layers; l++) out.push(this.heightAtCell(l, c, r));
    return out;
  }

  /** Walkable height nearest refY among layers, subject to the step limits. */
  probeCell(col, row, refY, up = this.stepUp, down = this.stepDown) {
    let best = null;
    let bestD = Infinity;
    for (let l = 0; l < this.layers; l++) {
      const h = this.heightAtCell(l, col, row);
      if (h === null) continue;
      const d = h - refY;
      if (d > up + EPS || d < -down - EPS) continue;
      const ad = Math.abs(d);
      if (ad < bestD) {
        bestD = ad;
        best = h;
      }
    }
    return best;
  }

  /** Foot height if a body of the configured radius can stand at (x, z), else null. */
  stand(x, z, refY, up = this.stepUp, down = this.stepDown) {
    const c = this.col(x);
    const r = this.row(z);
    const h = this.probeCell(c, r, refY, up, down);
    if (h === null) return null;
    return this.contact(x, z, h).blocked ? null : h;
  }

  /** Circle against occupied cell rectangles, with an outward contact normal. */
  contact(x, z, h) {
    const lim = Math.max(this.stepUp, this.stepDown, BODY_STEP);
    let nx = 0, nz = 0, blocked = false, nearest = Infinity;
    for (let r = this.row(z - this.radius); r <= this.row(z + this.radius); r++) {
      for (let c = this.col(x - this.radius); c <= this.col(x + this.radius); c++) {
        // Body cells use a symmetric step limit so a legal drop is not vetoed
        // by the ledge behind the player.
        if (this.probeCell(c, r, h, lim, lim) !== null) continue;
        const left = this.x0 + c * this.cell, top = this.z0 + r * this.cell;
        const dx = x - Math.max(left, Math.min(x, left + this.cell));
        const dz = z - Math.max(top, Math.min(z, top + this.cell));
        const d = Math.hypot(dx, dz);
        if (d >= this.radius - 1e-8) continue;
        blocked = true;
        if (d > 0 && d < nearest) {
          nearest = d;
          nx = dx / d;
          nz = dz / d;
        }
      }
    }
    return { blocked, nx, nz, depth: this.radius - nearest };
  }

  /**
   * Substep the full move, then slide along the wall contact when blocked.
   * Returns the new position plus which axes were blocked.
   */
  move(x, y, z, dx, dz) {
    const n = Math.max(1, Math.ceil(Math.hypot(dx, dz) / Math.min(SUBSTEP, this.cell / 2)));
    const sx = dx / n;
    const sz = dz / n;
    let blockedX = false;
    let blockedZ = false;
    for (let i = 0; i < n; i++) {
      const h = this.stand(x + sx, z + sz, y);
      if (h !== null) {
        x += sx;
        z += sz;
        y = h;
        continue;
      }
      let tx = sx, tz = sz, slid = false;
      for (let attempt = 0; attempt < 4; attempt++) {
        const contact = this.contact(x + tx, z + tz, y);
        if (!contact.blocked || !Number.isFinite(contact.depth)) break;
        tx += contact.nx * (contact.depth + 1e-7);
        tz += contact.nz * (contact.depth + 1e-7);
        const slideY = this.stand(x + tx, z + tz, y);
        // A push that cancels the move is not a slide: at a step edge it would
        // hold the walker in place every frame. Try the axis moves below instead.
        if (slideY !== null && tx * sx + tz * sz <= 1e-3 * (sx * sx + sz * sz)) break;
        if (slideY !== null) {
          x += tx;
          z += tz;
          y = slideY;
          blockedX ||= Math.abs(tx - sx) > EPS;
          blockedZ ||= Math.abs(tz - sz) > EPS;
          slid = true;
          break;
        }
      }
      if (slid) continue;
      // Steps and inside corners may have no single usable tangent.
      if (sx !== 0) {
        const h = this.stand(x + sx, z, y);
        if (h === null) blockedX = true;
        else {
          x += sx;
          y = h;
        }
      }
      if (sz !== 0) {
        const h = this.stand(x, z + sz, y);
        if (h === null) blockedZ = true;
        else {
          z += sz;
          y = h;
        }
      }
    }
    return { x, y, z, blockedX, blockedZ };
  }

  /**
   * Find somewhere to stand near (x, z), by default ignoring the step limits for the first
   * surface (teleport or spawn). Nudges outward up to maxNudge metres. `range` limits the
   * height difference from refY (AR keeps the phone on its own floor).
   */
  place(x, z, refY, maxNudge = 0.3, range = Infinity) {
    for (let d = 0; d <= maxNudge + EPS; d += this.cell) {
      const dirs = d === 0 ? [[0, 0]] : [[1, 0], [-1, 0], [0, 1], [0, -1], [0.7, 0.7], [-0.7, 0.7], [0.7, -0.7], [-0.7, -0.7]];
      for (const [ox, oz] of dirs) {
        const px = x + ox * d;
        const pz = z + oz * d;
        const h = this.stand(px, pz, refY, range, range);
        if (h !== null) return { x: px, y: h, z: pz };
      }
    }
    return null;
  }
}

/** Index of the floor whose y is nearest to the foot height. */
export function nearestFloorIndex(floors, footY) {
  let best = 0;
  let bestD = Infinity;
  floors.forEach((f, i) => {
    const d = Math.abs(f.y - footY);
    if (d < bestD) {
      bestD = d;
      best = i;
    }
  });
  return best;
}

/**
 * Per-cell height of the surface nearest floorY, among surfaces within +-range
 * of it (NaN elsewhere). Used to draw the level map once per level.
 */
export function levelHeights(grid, floorY, range = 1.2) {
  const out = new Float32Array(grid.width * grid.depth).fill(NaN);
  const stride = grid.width * grid.depth;
  for (let i = 0; i < stride; i++) {
    let best = NaN;
    let bestD = Infinity;
    for (let l = 0; l < grid.layers; l++) {
      const v = grid.data[l * stride + i];
      if (v === NOT_WALKABLE) continue;
      const d = Math.abs(v / 1000 - floorY);
      if (d <= range + EPS && d < bestD) {
        bestD = d;
        best = v / 1000;
      }
    }
    out[i] = best;
  }
  return out;
}
