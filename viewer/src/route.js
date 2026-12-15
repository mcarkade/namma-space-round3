import { NOT_WALKABLE, BODY_STEP, nearestFloorIndex } from './nav.js';

const DIRS = [[1, 0], [-1, 0], [0, 1], [0, -1], [1, 1], [1, -1], [-1, 1], [-1, -1]];
const DC = new Int8Array(DIRS.map((d) => d[0]));
const DR = new Int8Array(DIRS.map((d) => d[1]));
const EPS = 1e-8;
// Reconstructed floors are not perfectly flat: neighbouring cells differ by a
// few millimetres (classroom capture: median 3 mm, 99% under 25 mm). String
// pulling treats a line as level while each cell changes by at most FLAT_STEP
// and the whole line stays within FLAT_SPAN of its start; a stair edge (about
// 150 mm) still breaks it, so routes keep their stair points.
const FLAT_STEP = 30; // mm
const FLAT_SPAN = 80; // mm
// Walking costs more the closer it gets to a wall, up to this distance. Corridors up to twice this wide
// therefore route down their middle rather than along the inside of the next turn.
const WALL_RANGE = 1.0; // m

class Heap {
  constructor(size) {
    this.ids = new Int32Array(size);
    this.slots = new Int32Array(size);
    this.keys = new Float64Array(size);
  }

  reset() {
    this.size = 0;
    this.slots.fill(-1);
  }

  add(id, key) {
    const { ids, slots, keys } = this;
    let i = slots[id];
    if (i < 0) i = this.size++;
    while (i > 0) {
      const p = (i - 1) >> 1;
      if (keys[p] <= key) break;
      const prev = ids[p];
      ids[i] = prev;
      keys[i] = keys[p];
      slots[prev] = i;
      i = p;
    }
    ids[i] = id;
    keys[i] = key;
    slots[id] = i;
  }

  pop() {
    const { ids, slots, keys } = this;
    const top = ids[0];
    const last = --this.size;
    const id = ids[last], key = keys[last];
    slots[top] = -1;
    if (!this.size) return top;
    let i = 0;
    for (let child = 1; child < this.size; child = i * 2 + 1) {
      if (child + 1 < this.size && keys[child + 1] < keys[child]) child++;
      if (key <= keys[child]) break;
      const next = ids[child];
      ids[i] = next;
      keys[i] = keys[child];
      slots[next] = i;
      i = child;
    }
    ids[i] = id;
    keys[i] = key;
    slots[id] = i;
    return top;
  }
}

// Distance to a same-layer height discontinuity. A large value proves that
// the neighbourhood is flat and open. Close calls use all actual layers.
function flatDistance(nav, stride) {
  const { data, width, depth } = nav;
  const distance = new Uint8Array(data.length);
  for (let base = 0; base < data.length; base += stride) {
    for (let r = 1; r < depth - 1; r++) {
      for (let c = 1, i = base + r * width + c; c < width - 1; c++, i++) {
        const h = data[i];
        if (h === NOT_WALKABLE || data[i - 1] !== h || data[i + 1] !== h ||
          data[i - width] !== h || data[i + width] !== h) continue;
        distance[i] = 1 + Math.min(distance[i - 1], distance[i - width - 1], distance[i - width],
          distance[i - width + 1], 254);
      }
    }
    for (let r = depth - 2; r > 0; r--) {
      for (let c = width - 2, i = base + r * width + c; c > 0; c--, i--) {
        distance[i] = Math.min(distance[i], 1 + Math.min(distance[i + 1], distance[i + width - 1],
          distance[i + width], distance[i + width + 1]));
      }
    }
  }
  return distance;
}

function segmentHitsCell(ax, az, bx, bz, x, z, cell, radius2) {
  const right = x + cell, bottom = z + cell;
  const dxA = ax - Math.max(x, Math.min(right, ax));
  const dzA = az - Math.max(z, Math.min(bottom, az));
  const dxB = bx - Math.max(x, Math.min(right, bx));
  const dzB = bz - Math.max(z, Math.min(bottom, bz));
  if (Math.min(dxA * dxA + dzA * dzA, dxB * dxB + dzB * dzB) < radius2) return true;
  const vx = bx - ax, vz = bz - az;
  const length2 = vx * vx + vz * vz;
  if (!length2) return false;
  for (let i = 0; i < 4; i++) {
    const cx = i & 1 ? right : x, cz = i & 2 ? bottom : z;
    const t = Math.max(0, Math.min(1, ((cx - ax) * vx + (cz - az) * vz) / length2));
    const dx = ax + t * vx - cx, dz = az + t * vz - cz;
    if (dx * dx + dz * dz < radius2) return true;
  }
  return false;
}

export class Router {
  constructor(nav, floors = []) {
    this.nav = nav;
    this.floors = floors;
    this.stride = nav.width * nav.depth;
    this.up = (nav.stepUp + 1e-4) * 1000;
    this.down = (nav.stepDown + 1e-4) * 1000;
    // Same rule as NavGrid.contact: cells this close to the feet are not walls for the body.
    this.bodyStep = Math.max(this.up, this.down, (BODY_STEP + 1e-4) * 1000);
    this.flat = flatDistance(nav, this.stride);
    this.sweepClear = Math.ceil(nav.radius / nav.cell);
    this.safe = Math.ceil(nav.radius / nav.cell) + 1;
    this.wallRange = Math.ceil(WALL_RANGE / nav.cell);
    this.weights = new Float32Array(nav.data.length);
    this.checked = new Uint8Array(nav.data.length);
    this.edges = new Uint8Array(nav.data.length);
    this.costs = new Float64Array(nav.data.length);
    this.parents = new Int32Array(nav.data.length);
    this.heap = new Heap(nav.data.length);
  }

  surface(cell, ref) {
    const { data } = this.nav;
    let best = -1, nearest = Infinity;
    for (let id = cell; id < data.length; id += this.stride) {
      const h = data[id];
      const diff = h - ref;
      if (h !== NOT_WALKABLE && diff <= this.up && diff >= -this.down && Math.abs(diff) < nearest) {
        best = id;
        nearest = Math.abs(diff);
      }
    }
    return best;
  }

  point(id) {
    const { nav, stride } = this;
    const cell = id % stride;
    return [nav.cellX(cell % nav.width), nav.data[id] / 1000, nav.cellZ((cell / nav.width) | 0)];
  }

  weight(id, c, r) {
    if (this.flat[id] >= this.wallRange) return 1;
    if (this.weights[id]) return this.weights[id];
    const { nav, stride } = this;
    const { data, width, depth } = nav;
    const height = data[id];
    const lim = this.bodyStep;
    const range = this.wallRange;
    // Cardinal scans measure setback from corridor walls. Sweeps independently
    // check exact body clearance, including at corners.
    let nearest = range;
    for (let j = 0; j < 4; j++) {
      steps: for (let d = this.flat[id] + 1; d < nearest; d++) {
        const nc = c + DC[j] * d, nr = r + DR[j] * d;
        if (nc >= 0 && nc < width && nr >= 0 && nr < depth) {
          for (let cell = nr * width + nc; cell < data.length; cell += stride) {
            const h = data[cell];
            if (h !== NOT_WALKABLE && Math.abs(h - height) <= lim) continue steps;
          }
        }
        nearest = d;
        break;
      }
    }
    const setback = (nearest - 0.5) * nav.cell;
    return this.weights[id] = nearest < range && setback < nav.radius - EPS
      ? Infinity : 1 + 2 * ((range - nearest) / range) ** 2;
  }

  // Sweep the body within one centre cell. Foot height changes only when the
  // centre crosses into the next cell and walking selects a new surface.
  sweep(ax, az, bx, bz, h) {
    const { nav } = this;
    const { radius: rad, cell, data, width, depth } = nav;
    const lim = this.bodyStep;
    const radius2 = Math.max(0, rad - EPS) ** 2;
    const c0 = nav.col(Math.min(ax, bx) - rad), c1 = nav.col(Math.max(ax, bx) + rad);
    const r0 = nav.row(Math.min(az, bz) - rad), r1 = nav.row(Math.max(az, bz) + rad);
    for (let r = r0; r <= r1; r++) {
      cells: for (let c = c0; c <= c1; c++) {
        if (r >= 0 && r < depth && c >= 0 && c < width) {
          for (let id = r * width + c; id < data.length; id += this.stride) {
            const v = data[id];
            if (v !== NOT_WALKABLE && Math.abs(v - h) <= lim) continue cells;
          }
        }
        if (segmentHitsCell(ax, az, bx, bz, nav.x0 + c * cell, nav.z0 + r * cell, cell, radius2)) return false;
      }
    }
    return true;
  }

  canCrossCorner(c, r, nc, nr, before, after) {
    const { nav } = this;
    for (const cell of [r * nav.width + nc, nr * nav.width + c]) {
      const side = this.surface(cell, before);
      if (side < 0) return false;
      const diff = after - nav.data[side];
      if (diff > this.up || diff < -this.down) return false;
    }
    return true;
  }

  // Traverse the grid crossings of a line, including both heights at steps.
  // String pulling uses flatOnly so the route retains stair points.
  trace(a, b, flatOnly = false) {
    const { nav } = this;
    const [x, y, z] = a;
    const dx = b[0] - x, dz = b[2] - z;
    let c = nav.col(x), r = nav.row(z), t = 0, cost = 0, ref = y * 1000;
    const endC = nav.col(b[0]), endR = nav.row(b[2]);
    const dc = Math.sign(dx), dr = Math.sign(dz);
    const length = Math.hypot(dx, dz);
    for (;;) {
      if (c < 0 || c >= nav.width || r < 0 || r >= nav.depth) return Infinity;
      const id = this.surface(r * nav.width + c, ref);
      if (id < 0) return Infinity;
      const h = nav.data[id];
      if (flatOnly && (Math.abs(h - ref) > FLAT_STEP || Math.abs(h - y * 1000) > FLAT_SPAN)) return Infinity;
      const tx = c === endC ? Infinity : (nav.x0 + (c + (dc > 0 ? 1 : 0)) * nav.cell - x) / dx;
      const tz = r === endR ? Infinity : (nav.z0 + (r + (dr > 0 ? 1 : 0)) * nav.cell - z) / dz;
      const end = c === endC && r === endR;
      const next = end ? 1 : Math.max(t, Math.min(1, tx, tz));
      if (this.flat[id] < this.sweepClear &&
        !this.sweep(x + t * dx, z + t * dz, x + next * dx, z + next * dz, h)) return Infinity;
      if (flatOnly) cost += (next - t) * length * this.weight(id, c, r);
      if (end) return Math.abs(h - b[1] * 1000) < EPS ? cost : Infinity;
      const nc = tx <= tz + 1e-12 ? c + dc : c;
      const nr = tz <= tx + 1e-12 ? r + dr : r;
      if (nc !== c && nr !== r && this.flat[id] < this.safe) {
        const nextId = this.surface(nr * nav.width + nc, h);
        if (nextId < 0 || !this.canCrossCorner(c, r, nc, nr, h, nav.data[nextId])) return Infinity;
      }
      c = nc;
      r = nr;
      ref = h;
      t = next;
    }
  }

  connected(id, next, dir) {
    if (this.flat[id] >= this.safe) return true;
    const bit = 1 << dir;
    if (!(this.checked[id] & bit)) {
      if (Number.isFinite(this.trace(this.point(id), this.point(next)))) this.edges[id] |= bit;
      this.checked[id] |= bit;
    }
    return Boolean(this.edges[id] & bit);
  }

  anchor(at, toTarget = false) {
    const { nav } = this;
    if (nav.stand(at[0], at[2], at[1], 0, 0) !== at[1]) return -1;
    const c = nav.col(at[0]), r = nav.row(at[2]);
    let best = -1, nearest = Infinity;
    for (let j = r - 1; j <= r + 1; j++) {
      for (let i = c - 1; i <= c + 1; i++) {
        if (i < 0 || i >= nav.width || j < 0 || j >= nav.depth) continue;
        for (let id = j * nav.width + i; id < nav.data.length; id += this.stride) {
          if (nav.data[id] === NOT_WALKABLE) continue;
          const p = this.point(id);
          const d = Math.hypot(p[0] - at[0], p[1] - at[1], p[2] - at[2]);
          if (d < nearest && Number.isFinite(toTarget ? this.trace(p, at) : this.trace(at, p))) {
            nearest = d;
            best = id;
          }
        }
      }
    }
    return best;
  }

  /** Find a body-clear walking path. An inexact result ends at the closest reachable centre. */
  find(start, target) {
    const first = this.anchor(start);
    if (first < 0) return { points: [start], length: 0, floors: [nearestFloorIndex(this.floors, start[1])], exact: false };
    const { nav, costs, parents, heap, flat, safe, stride, wallRange } = this;
    const { width, depth, cell, data } = nav;
    const [tx, ty, tz] = target;
    const goal = this.anchor(target, true);
    const hasGoal = goal >= 0;
    const goalCell = goal % stride, goalC = goalCell % width, goalR = (goalCell / width) | 0;
    const goalY = data[goal] / 1000;
    costs.fill(Infinity);
    heap.reset();
    costs[first] = 0;
    parents[first] = -1;
    heap.add(first, 0);

    const targetC = (tx - nav.x0) / cell - 0.5;
    const targetR = (tz - nav.z0) / cell - 0.5;
    const remaining2 = (c, r, h) => ((c - targetC) * cell) ** 2 + ((r - targetR) * cell) ** 2 + (h / 1000 - ty) ** 2;
    const heuristic = (c, r, h) => {
      const dx = Math.abs(c - goalC), dz = Math.abs(r - goalR);
      const horizontal = (Math.max(dx, dz) + (Math.SQRT2 - 1) * Math.min(dx, dz)) * cell;
      return Math.sqrt(horizontal * horizontal + (h / 1000 - goalY) ** 2);
    };
    const moves = Int32Array.from(DIRS, ([dc, dr]) => dc + dr * width);
    const interior = Math.max(safe, wallRange);
    const diag = cell * Math.SQRT2;
    let best = first, nearest = Infinity, exact = false;
    while (heap.size) {
      const id = heap.pop();
      const index = id % stride;
      const c = index % width, r = (index / width) | 0;
      const h = data[id], baseCost = costs[id];
      const d2 = remaining2(c, r, h);
      if (d2 < nearest) {
        nearest = d2;
        best = id;
      }
      if (hasGoal && index === goalCell && h === data[goal]) {
        best = id;
        exact = true;
        break;
      }
      // Interior cells dominate large rooms. All eight moves are known to be
      // flat and clear here, and all adjacent cells have unit cost.
      if (flat[id] > interior) {
        for (let dir = 0; dir < 8; dir++) {
          const next = id + moves[dir];
          const cost = baseCost + (dir < 4 ? cell : diag);
          if (cost >= costs[next] - EPS) continue;
          costs[next] = cost;
          parents[next] = id;
          heap.add(next, hasGoal ? cost + heuristic(c + DC[dir], r + DR[dir], h) : cost);
        }
        continue;
      }
      const weight = this.weight(id, c, r);
      const open = flat[id] >= safe;
      for (let dir = 0; dir < 8; dir++) {
        const dc = DC[dir], dr = DR[dir];
        const nc = c + dc, nr = r + dr;
        if (nc < 0 || nc >= width || nr < 0 || nr >= depth) continue;
        const offset = moves[dir];
        const next = open ? id + offset : this.surface(index + offset, h);
        if (next < 0 || baseCost >= costs[next]) continue;
        const step = dir < 4 ? cell : diag;
        const rise = (data[next] - h) / 1000;
        const distance = rise === 0 ? step : Math.sqrt(step * step + rise * rise);
        const cost = baseCost + distance * (weight + this.weight(next, nc, nr)) * 0.5;
        if (cost >= costs[next] - EPS || !this.connected(id, next, dir)) continue;
        costs[next] = cost;
        parents[next] = id;
        heap.add(next, hasGoal ? cost + heuristic(nc, nr, data[next]) : cost);
      }
    }
    const ids = [];
    for (let id = best; id >= 0; id = parents[id]) ids.push(id);
    ids.reverse();
    const points = [start];
    const append = (p) => {
      if (p.some((v, i) => Math.abs(v - points.at(-1)[i]) > EPS)) points.push(p);
    };
    append(this.point(ids[0]));
    for (let i = 0; i < ids.length - 1;) {
      const a = this.point(ids[i]);
      let end = Math.min(ids.length - 1, i + 120);
      while (end > i + 1) {
        const b = this.point(ids[end]);
        const original = costs[ids[end]] - costs[ids[i]];
        if (Math.abs(a[1] - b[1]) * 1000 <= FLAT_SPAN && this.trace(a, b, true) <= original * 1.015 + 0.005) break;
        end = i + Math.ceil((end - i) / 2);
      }
      append(this.point(ids[end]));
      i = end;
    }
    if (exact) append(target);

    let length = 0;
    const floors = [];
    for (let i = 0; i < points.length; i++) {
      const [x, y, z] = points[i];
      if (i > 0) {
        const [px, py, pz] = points[i - 1];
        length += Math.hypot(x - px, y - py, z - pz);
      }
      const floor = nearestFloorIndex(this.floors, y);
      if (floor !== floors.at(-1)) floors.push(floor);
    }
    return { points, length, floors, exact };
  }
}
