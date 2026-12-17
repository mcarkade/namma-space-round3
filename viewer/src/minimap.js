// Corner minimap and full-screen map. Each level is rasterised ONCE into an
// offscreen canvas (in nav-grid cell units); every later frame is just a drawImage
// plus the route, POIs and player marker.
//
// The corner map turns with the walker, so ahead is always up. The full map is
// turned once per scene so the walls stand square to the screen and the
// building's long side runs along the screen's long side.
import { NOT_WALKABLE, levelHeights, nearestFloorIndex } from './nav.js';
import { applyLink } from './transfers.js';

const RANGE = 1.2; // metres either side of the level height that still count as "this level"
const SMALL_VIEW = 7; // metres from the player to the minimap edge
const SMALL_AHEAD = 0.62; // the walker sits this far down the corner map, so more of the way ahead shows
const BIG_PAD = 0.6; // metres of margin around a level on the full map
const FLOOR_RGB = [226, 231, 238];
const RAMP_RGB = [138, 180, 255];
// Same colours as the category dots on the wall labels.
const PIN_COLORS = { room: '#e6e8ec', facility: '#6cb6ff', item: '#6fdc9f', zone: '#f2c46d' };

/** World (x, z) to canvas pixels: rotate by `angle`, scale, put (wx, wz) at (sx, sy). */
function makeView(li, angle, scale, wx, wz, sx, sy) {
  const a = scale * Math.cos(angle), b = scale * Math.sin(angle);
  return { li, angle, scale, a, b, c: -b, d: a, e: sx - (a * wx - b * wz), f: sy - (b * wx + a * wz) };
}

export function toScreen(v, x, z) {
  return [v.a * x + v.c * z + v.e, v.b * x + v.d * z + v.f];
}

export function toWorld(v, px, py) {
  const det = v.a * v.d - v.b * v.c;
  const dx = px - v.e, dy = py - v.f;
  return [(v.d * dx - v.c * dy) / det, (v.a * dy - v.b * dx) / det];
}

function drawPlan(ctx, plan) {
  ctx.save();
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = 'high';
  ctx.globalAlpha = 0.64;
  ctx.transform(plan.a, plan.b, -plan.b, plan.a, plan.tx, plan.tz);
  ctx.drawImage(plan.picture, 0, 0);
  ctx.restore();
}

/** Screen angle of the walker's forward direction before any map rotation. */
const headingAngle = (yaw) => Math.atan2(-Math.cos(yaw), -Math.sin(yaw)); // forward = (-sin, -cos) on (x, z)

// Put names on either side of a crowded corridor, leaving the floor free for clicks.
export function drawLabels(map, active, suggested) {
  const ctx = map.big;
  const view = map.bigView;
  const { clientWidth: width, clientHeight: height } = ctx.canvas;
  const dpr = ctx.canvas.width / width;
  const pins = map.bigPois(view.li).map((poi) => {
    const [px, py] = toScreen(view, poi.position[0], poi.position[2]);
    return { x: px / dpr, y: py / dpr, poi };
  }).filter(({ x, y }) => x >= 0 && x <= width && y >= 0 && y <= height);
  const labels = [];
  ctx.save();
  ctx.scale(dpr, dpr);
  ctx.font = '600 12px system-ui';
  ctx.textBaseline = 'middle';
  ctx.textAlign = 'center';
  for (const { x, y, poi } of pins) {
    const selected = poi === active;
    const name = poi.name.trim() || 'New place';
    const w = Math.min(ctx.measureText(name).width + 14, 170, width - 6);
    const vertical = height > width;
    // Start on the side away from the opposite door. Alternate when two labels would collide.
    const neighbour = pins.find((p) => p.poi !== poi &&
      (vertical ? Math.abs(p.y - y) < 10 : Math.abs(p.x - x) < 10));
    const side = neighbour && (vertical ? neighbour.x < x : neighbour.y < y) ? 1 : -1;
    const options = vertical
      ? [side, -side].flatMap((d) => [0, -24, 24].map((dy) => [x + (w / 2 + 22) * d, y + dy]))
      : [side, -side, 1.8 * side, -1.8 * side].map((d) => [Math.max(3 + w / 2, Math.min(width - 3 - w / 2, x)), y + d * 30]);
    const label = options.find(([tx, ty]) => tx > w / 2 && tx < width - w / 2 && ty > 11 && ty < height - 11 &&
      !pins.some((p) => Math.abs(p.x - tx) < w / 2 + 9 && Math.abs(p.y - ty) < 19) &&
      !labels.some((l) => Math.abs(l.x - tx) < (w + l.w) / 2 + 3 && Math.abs(l.y - ty) < 22));
    const ink = '#101a28';
    const accent = suggested ? '#f2c46d' : '#69d9ff';
    if (selected) {
      ctx.beginPath();
      ctx.arc(x, y, 11, 0, Math.PI * 2);
      ctx.lineWidth = 5;
      ctx.strokeStyle = ink;
      ctx.stroke();
      ctx.lineWidth = 3;
      ctx.strokeStyle = accent;
      ctx.stroke();
    }
    if (!label) continue;
    const [cx, cy] = label;
    const dir = vertical ? Math.sign(cx - x) : Math.sign(cy - y);
    const offset = dir * (selected ? 13 : 7);
    ctx.beginPath();
    ctx.moveTo(x + (vertical ? offset : 0), y + (vertical ? 0 : offset));
    ctx.lineTo(vertical ? cx - dir * w / 2 : cx, vertical ? cy : cy - dir * 10);
    ctx.lineWidth = 1;
    ctx.strokeStyle = selected ? accent : '#8899af';
    ctx.stroke();
    ctx.beginPath();
    ctx.roundRect(cx - w / 2, cy - 10, w, 20, 5);
    ctx.fillStyle = selected ? accent : '#293443';
    ctx.fill();
    ctx.fillStyle = selected ? ink : '#f5f7fa';
    ctx.fillText(name, cx, cy, w - 10);
    labels.push({ x: cx, y: cy, w, poi });
  }
  ctx.restore();
  return labels;
}

/**
 * Corner-map names that cover no pin, walker or other name. Nearest to the walker first;
 * a name goes right of its pin, else left, else is left out.
 * `dots` are [x, y, radius] circles to keep clear; `half` is half a text line's height.
 */
export function smallLabels(pins, dots, { width, height, gap, half, near, measure }) {
  const order = near ? [...pins].sort((a, b) =>
    Math.hypot(a.px - near[0], a.py - near[1]) - Math.hypot(b.px - near[0], b.py - near[1])) : pins;
  const labelled = [];
  for (const { poi, px, py } of order) {
    if (py - half < 0 || py + half > height) continue;
    const label = poi.name.length > 17 ? poi.name.slice(0, 16) + '…' : poi.name;
    const w = measure(label);
    const clear = (lx) => lx >= 0 && lx + w <= width &&
      !dots.some(([x, y, r]) => x + r > lx && x - r < lx + w && Math.abs(y - py) < half + r) &&
      !labelled.some((l) => lx < l.lx + l.w && lx + w > l.lx && Math.abs(l.py - py) < 2 * half + 1);
    const lx = [px + gap, px - gap - w].find(clear);
    if (lx !== undefined) labelled.push({ poi, label, lx, py, w });
  }
  return labelled;
}

/**
 * Dominant wall direction of a walkable mask (row-major, width x depth), in radians within [-pi/4, pi/4].
 * Edge gradients of the lightly blurred mask vote with angle x4, so walls at right angles agree.
 */
export function wallAngle(mask, width, depth, blur = 2) {
  const W = width + 1, sum = new Float64Array(W * (depth + 1));
  for (let r = 0; r < depth; r++) {
    for (let c = 0; c < width; c++) {
      sum[(r + 1) * W + c + 1] = mask[r * width + c] + sum[r * W + c + 1] + sum[(r + 1) * W + c] - sum[r * W + c];
    }
  }
  const box = (r, c) => {
    const r0 = Math.max(0, r - blur), r1 = Math.min(depth, r + blur + 1);
    const c0 = Math.max(0, c - blur), c1 = Math.min(width, c + blur + 1);
    return sum[r1 * W + c1] - sum[r0 * W + c1] - sum[r1 * W + c0] + sum[r0 * W + c0];
  };
  let vc = 0, vs = 0;
  for (let r = 1; r < depth - 1; r++) {
    for (let c = 1; c < width - 1; c++) {
      const gx = box(r, c + 1) - box(r, c - 1), gz = box(r + 1, c) - box(r - 1, c);
      const w = gx * gx + gz * gz;
      if (!w) continue;
      const a = 4 * Math.atan2(gz, gx);
      vc += w * Math.cos(a);
      vs += w * Math.sin(a);
    }
  }
  return vc || vs ? Math.atan2(vs, vc) / 4 : 0;
}

export class Minimap {
  /**
   * @param {import('./nav.js').NavGrid} nav
   * @param {{name:string,y:number}[]} floors
   */
  constructor(nav, floors, els) {
    this.nav = nav;
    this.levels = (floors.length ? floors : [{ name: 'Level', y: 0, all: true }]).map((f, i) => ({ ...f, index: i }));
    this.els = els;
    this.cache = new Map();
    this.small = els.small?.getContext('2d');
    this.big = els.big.getContext('2d');
    this.bigView = null; // makeView() result, for click mapping
    this.axis = undefined; // angle of the building's long axis, found on first use
    this.labels = true; // place names beside the map pins
    this.pickingLocation = false;
    this.planImages = new Map();
    this.showPlan = true;
    this.lastKey = '';
    this.pois = [];
    this.routes = [];
    // Feet within `band` of a floor's level count as on that floor; between
    // bands (on the stairs) the walker keeps the floor they came from.
    const ys = this.levels.map((l) => l.y).sort((a, b) => a - b);
    const gap = Math.min(...ys.slice(1).map((y, i) => y - ys[i]));
    this.band = Number.isFinite(gap) ? 0.3 * gap : Infinity;
    this.walker = undefined;
    this.joined = []; // areas behind doors, drawn in place on the full map
  }

  /**
   * Show the areas behind doors on the full map, placed by their door links.
   * @param {{map: Minimap, link: object, level: number, farLevel: number, area: object}[]} areas
   */
  join(areas) {
    this.joined = areas.map((j) => ({
      ...j,
      turn: Math.atan2(j.link.sin, j.link.cos),
      pois: (j.map.pois[j.farLevel] ?? []).map((p) => {
        const [x, z] = applyLink(j.link, p.position[0], p.position[2]);
        return { ...p, position: [x, p.position[1], z], source: p, area: j.area };
      }),
    }));
    this.axis = undefined;
  }

  /** Pins on the full map: this area's, then those of the areas joined to this level. */
  bigPois(li) {
    const own = this.pois[li] ?? [];
    const far = this.joined.filter((j) => j.level === li).flatMap((j) => j.pois);
    return far.length ? [...own, ...far] : own;
  }

  /** The editor shares the floor rasters but keeps its own pins, pan and zoom. */
  editorView(big) {
    const map = new Minimap(this.nav, this.levels, { big });
    map.cache = this.cache;
    map.planImages = this.planImages;
    return map;
  }

  /** Floor index for a height, or null on the stairs between floors. */
  levelAt(footY) {
    const i = this.currentLevel(footY);
    return Math.abs(footY - this.levels[i].y) <= this.band ? i : null;
  }

  /** The walker's floor. A half-landing midway between two floors would flip
   * the nearest floor back and forth; this only changes near a floor's level. */
  playerLevel(footY) {
    const i = this.levelAt(footY);
    if (i !== null || this.walker === undefined) this.walker = i ?? this.currentLevel(footY);
    return this.walker;
  }

  /** Rasterise (once) and return {canvas, heights, bbox} for a level. */
  level(i) {
    let lv = this.cache.get(i);
    if (lv) return lv;
    const { nav } = this;
    const def = this.levels[i];
    const heights = levelHeights(nav, def.y, def.all ? Infinity : RANGE);
    const s = Math.max(1, Math.min(4, Math.floor(1600 / Math.max(nav.width, nav.depth))));
    const canvas = document.createElement('canvas');
    canvas.width = nav.width * s;
    canvas.height = nav.depth * s;
    const ctx = canvas.getContext('2d');
    const img = ctx.createImageData(canvas.width, canvas.height);
    const cells = [];
    for (let r = 0; r < nav.depth; r++) {
      for (let c = 0; c < nav.width; c++) {
        const h = heights[r * nav.width + c];
        if (Number.isNaN(h)) continue;
        cells.push(nav.cellX(c), nav.cellZ(r));
        const t = def.all ? 0 : Math.min(1, Math.abs(h - def.y) / RANGE);
        const rgb = t < 0.04 ? FLOOR_RGB : FLOOR_RGB.map((v, k) => v + (RAMP_RGB[k] - v) * Math.min(1, 0.45 + t));
        for (let yy = 0; yy < s; yy++) {
          for (let xx = 0; xx < s; xx++) {
            const o = ((r * s + yy) * canvas.width + c * s + xx) * 4;
            img.data[o] = rgb[0];
            img.data[o + 1] = rgb[1];
            img.data[o + 2] = rgb[2];
            img.data[o + 3] = 235;
          }
        }
      }
    }
    ctx.putImageData(img, 0, 0);
    if (!cells.length) {
      // Nothing walkable on this level: show the whole grid.
      cells.push(nav.x0, nav.z0, nav.x0 + nav.width * nav.cell, nav.z0 + nav.depth * nav.cell);
    }
    lv = { canvas, heights, cells: Float32Array.from(cells), extents: new Map() };
    this.cache.set(i, lv);
    return lv;
  }

  /** The wall direction along the building's longer side, on (x, z). */
  longAxis() {
    if (this.axis === undefined) this.axis = this.axisWith(this.joined);
    return this.axis;
  }

  /** The long-axis angle when `joined` areas are drawn beside this one. */
  axisWith(joined) {
    const { nav } = this, n = nav.width * nav.depth, mask = new Uint8Array(n);
    for (let i = 0; i < nav.layers * n; i++) if (nav.data[i] !== NOT_WALKABLE) mask[i % n] = 1;
    const wall = wallAngle(mask, nav.width, nav.depth);
    let u = 0, v = 0;
    for (let i = 0; i < this.levels.length; i++) {
      const [u0, v0, u1, v1] = this.extentWith(i, -wall, joined, false);
      u = Math.max(u, u1 - u0);
      v = Math.max(v, v1 - v0);
    }
    return v > u ? wall + Math.PI / 2 : wall;
  }

  /** Rotated extent of level `li` with the joined areas (and plans, if `plans`) around it. */
  extentWith(li, angle, joined = this.joined, plans = this.showPlan) {
    let [u0, v0, u1, v1] = this.rotatedExtent(li, angle);
    const cos = Math.cos(angle), sin = Math.sin(angle);
    const grow = (x, z, pad) => {
      const u = cos * x - sin * z, v = sin * x + cos * z;
      u0 = Math.min(u0, u - pad);
      v0 = Math.min(v0, v - pad);
      u1 = Math.max(u1, u + pad);
      v1 = Math.max(v1, v + pad);
    };
    if (plans) for (const [x, z] of this.planImages.get(li)?.corners ?? []) grow(x, z, BIG_PAD);
    for (const j of joined) {
      if (j.level !== li) continue;
      const [a0, b0, a1, b1] = j.map.rotatedExtent(j.farLevel, angle + Math.atan2(j.link.sin, j.link.cos));
      const ou = cos * j.link.tx - sin * j.link.tz, ov = sin * j.link.tx + cos * j.link.tz;
      u0 = Math.min(u0, a0 + ou);
      v0 = Math.min(v0, b0 + ov);
      u1 = Math.max(u1, a1 + ou);
      v1 = Math.max(v1, b1 + ov);
      if (plans) for (const [x, z] of j.map.planImages.get(j.farLevel)?.corners ?? []) grow(...applyLink(j.link, x, z), BIG_PAD);
    }
    return [u0, v0, u1, v1];
  }

  /** World (x, z) box around level `li`, its plan and the joined areas. */
  boundsWith(li) {
    const { nav } = this;
    const pts = [[nav.x0, nav.z0], [nav.x0 + nav.width * nav.cell, nav.z0 + nav.depth * nav.cell]];
    if (this.showPlan) pts.push(...(this.planImages.get(li)?.corners ?? []));
    for (const j of this.joined) {
      if (j.level !== li) continue;
      const g = j.map.nav, x1 = g.x0 + g.width * g.cell, z1 = g.z0 + g.depth * g.cell;
      for (const [x, z] of [[g.x0, g.z0], [x1, g.z0], [g.x0, z1], [x1, z1]]) pts.push(applyLink(j.link, x, z));
    }
    const xs = pts.map(([x]) => x), zs = pts.map(([, z]) => z);
    return [Math.min(...xs), Math.min(...zs), Math.max(...xs), Math.max(...zs)];
  }

  /** Extent of a level's walkable cells after rotating by `angle`: [u0, v0, u1, v1] in metres. */
  rotatedExtent(li, angle) {
    const lv = this.level(li);
    const key = angle.toFixed(6);
    let ext = lv.extents.get(key);
    if (ext) return ext;
    const cos = Math.cos(angle), sin = Math.sin(angle), { cells } = lv;
    let u0 = Infinity, v0 = Infinity, u1 = -Infinity, v1 = -Infinity;
    for (let k = 0; k < cells.length; k += 2) {
      const u = cos * cells[k] - sin * cells[k + 1];
      const v = sin * cells[k] + cos * cells[k + 1];
      if (u < u0) u0 = u;
      if (u > u1) u1 = u;
      if (v < v0) v0 = v;
      if (v > v1) v1 = v;
    }
    ext = [u0 - BIG_PAD, v0 - BIG_PAD, u1 + BIG_PAD, v1 + BIG_PAD];
    lv.extents.set(key, ext);
    return ext;
  }

  currentLevel(footY) {
    return this.levels.length === 1 ? 0 : nearestFloorIndex(this.levels, footY);
  }

  setPois(pois) {
    this.pois = this.levels.map((_, i) => pois.filter((p) => p.floor === i));
    this.lastKey = '';
  }

  setRoute(levelSegments, endpoint) {
    this.routeEnd = endpoint;
    this.routes = levelSegments.map((segments) => {
      const path = new Path2D();
      let last;
      for (const [a, b] of segments) {
        if (!last || a[0] !== last[0] || a[2] !== last[2]) path.moveTo(a[0], a[2]);
        path.lineTo(b[0], b[2]);
        last = b;
      }
      return segments.length ? path : null;
    });
    this.lastKey = '';
  }

  /** Redraw the corner map. Skips work when nothing visible changed. */
  drawSmall(player) {
    const li = this.playerLevel(player.pos.y);
    const cv = this.els.small;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const css = cv.clientWidth || 168;
    const key = `${css}|${dpr}|${li}|${player.pos.x.toFixed(2)}|${player.pos.z.toFixed(2)}|${player.yaw.toFixed(2)}`;
    if (key === this.lastKey) return li;
    this.lastKey = key;

    if (cv.width !== Math.round(css * dpr)) cv.width = cv.height = Math.round(css * dpr);
    const ctx = this.small;
    const size = cv.width;
    const ppm = size / (2 * SMALL_VIEW);
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, size, size);
    // Heading up: turn the map so the walker's forward direction points up the canvas.
    const angle = -Math.PI / 2 - headingAngle(player.yaw);
    const sx = size / 2, sy = size * SMALL_AHEAD;
    const v = makeView(li, angle, ppm, player.pos.x, player.pos.z, sx, sy);
    this.smallView = v;
    ctx.setTransform(v.a, v.b, v.c, v.d, v.e, v.f);
    this._drawLevel(ctx, li);
    this._drawRoute(ctx, li, (2.8 * dpr) / ppm);
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    this._drawPois(ctx, v, dpr, true, [sx, sy]);
    this._drawRouteEnd(ctx, v, dpr, true);
    this._marker(ctx, sx, sy, -Math.PI / 2, dpr);
    return li;
  }

  /** Redraw the large map for level `li`, with the walker unless `player` is null. */
  drawBig(player, li) {
    const cv = this.els.big;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = cv.clientWidth;
    const h = cv.clientHeight;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
      cv.width = Math.round(w * dpr);
      cv.height = Math.round(h * dpr);
    }
    // Fixed: the long axis runs along the canvas's long side. Both floors share
    // the angle, so switching tabs never spins the map.
    const axis = this.longAxis();
    const angle = cv.width >= cv.height ? -axis : Math.PI / 2 - axis;
    const plan = this.showPlan ? this.planImages.get(li) : null;
    const joined = this.joined.filter((j) => j.level === li);
    const [u0, v0, u1, v1] = this.extentWith(li, angle);
    const fit = Math.min(cv.width / (u1 - u0), cv.height / (v1 - v0));
    // The extent's centre in rotated coordinates, turned back into world (x, z).
    const cu = (u0 + u1) / 2, cv0 = (v0 + v1) / 2;
    let wx = Math.cos(angle) * cu + Math.sin(angle) * cv0;
    let wz = -Math.sin(angle) * cu + Math.cos(angle) * cv0;
    // Zoomed in (wheel or drag on the map), the view keeps its own centre.
    const zoom = this.zoom ?? 1;
    if (zoom > 1 && this.center) {
      const [x0, z0, x1, z1] = this.boundsWith(li);
      wx = Math.max(x0, Math.min(x1, this.center[0]));
      wz = Math.max(z0, Math.min(z1, this.center[1]));
    }
    this.center = [wx, wz];
    const scale = fit * zoom;
    const v = makeView(li, angle, scale, wx, wz, cv.width / 2, cv.height / 2);
    this.bigView = v;
    const ctx = this.big;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, cv.width, cv.height);
    ctx.setTransform(v.a, v.b, v.c, v.d, v.e, v.f);
    // Plans first, then every floor over them, this area's last.
    const placed = (j, draw) => {
      ctx.save();
      ctx.transform(j.link.cos, j.link.sin, -j.link.sin, j.link.cos, j.link.tx, j.link.tz);
      draw();
      ctx.restore();
    };
    const farPlans = joined.map((j) => this.showPlan && j.map.planImages.get(j.farLevel));
    joined.forEach((j, k) => farPlans[k] && placed(j, () => drawPlan(ctx, farPlans[k])));
    if (plan) drawPlan(ctx, plan);
    joined.forEach((j, k) => placed(j, () => {
      ctx.globalAlpha = farPlans[k] || plan ? 0.7 : 1;
      j.map._drawLevel(ctx, j.farLevel);
    }));
    ctx.globalAlpha = plan ? 0.7 : 1;
    this._drawLevel(ctx, li);
    ctx.globalAlpha = 1;
    this._drawRoute(ctx, li, (4 * dpr) / scale);
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    this._drawPois(ctx, v, dpr, false);
    this.pinLabels = [];
    if (this.labels) {
      const end = this.routeEnd;
      const active = end && this.pois[li]?.find((p) => p.position.every((x, i) => Math.abs(x - end[i]) < 0.05));
      this.pinLabels = drawLabels(this, active);
    }
    this._drawRouteEnd(ctx, v, dpr, false);
    if (player && this.playerLevel(player.pos.y) === li) {
      const [px, py] = toScreen(v, player.pos.x, player.pos.z);
      this._marker(ctx, px, py, headingAngle(player.yaw) + angle, dpr * 1.4);
    }
  }

  _drawLevel(ctx, li) {
    const { canvas } = this.level(li);
    const { nav } = this;
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(canvas, nav.x0, nav.z0, nav.width * nav.cell, nav.depth * nav.cell);
  }

  _drawRoute(ctx, li, width) {
    const route = this.routes[li];
    if (!route) return;
    ctx.lineCap = ctx.lineJoin = 'round';
    ctx.strokeStyle = '#17355a';
    ctx.lineWidth = width * 1.8;
    ctx.stroke(route);
    ctx.strokeStyle = '#20bade';
    ctx.lineWidth = width;
    ctx.stroke(route);
  }

  _drawRouteEnd(ctx, view, dpr, small) {
    if (!this.routeEnd || this.currentLevel(this.routeEnd[1]) !== view.li) return;
    const [px, py] = toScreen(view, this.routeEnd[0], this.routeEnd[2]);
    ctx.beginPath();
    ctx.arc(px, py, (small ? 4 : 6) * dpr, 0, Math.PI * 2);
    ctx.fillStyle = '#20bade';
    ctx.fill();
    ctx.strokeStyle = '#f6f8fc';
    ctx.lineWidth = 1.5 * dpr;
    ctx.stroke();
  }

  _drawPois(ctx, view, dpr, small, walker) {
    const radius = (small ? 3.5 : 6) * dpr;
    const pins = (small ? this.pois[view.li] ?? [] : this.bigPois(view.li)).map((poi) => {
      const [px, py] = toScreen(view, poi.position[0], poi.position[2]);
      return { poi, px, py };
    }).filter(({ px, py }) => px >= 0 && px <= ctx.canvas.width && py >= 0 && py <= ctx.canvas.height);
    for (const { poi, px, py } of pins) {
      ctx.beginPath();
      ctx.arc(px, py, radius, 0, Math.PI * 2);
      ctx.fillStyle = PIN_COLORS[poi.category] ?? PIN_COLORS.room;
      ctx.fill();
      ctx.lineWidth = 1.5 * dpr;
      ctx.strokeStyle = 'rgba(14, 17, 23, 0.9)';
      ctx.stroke();
    }
    if (!small || !this.labels) return;

    ctx.font = `600 ${9 * dpr}px system-ui`;
    ctx.textBaseline = 'middle';
    const dots = pins.map(({ px, py }) => [px, py, radius + dpr]);
    if (walker) dots.push([walker[0], walker[1], 6 * dpr]);
    if (this.routeEnd && this.currentLevel(this.routeEnd[1]) === view.li) {
      dots.push([...toScreen(view, this.routeEnd[0], this.routeEnd[2]), 5 * dpr]);
    }
    const labelled = smallLabels(pins, dots, {
      width: ctx.canvas.width, height: ctx.canvas.height, gap: radius + 3 * dpr, half: 6 * dpr, near: walker,
      measure: (text) => ctx.measureText(text).width,
    });
    for (const { label, lx, py } of labelled) {
      ctx.lineJoin = 'round';
      ctx.lineWidth = 3 * dpr;
      ctx.strokeStyle = 'rgba(14, 17, 23, 0.85)';
      ctx.strokeText(label, lx, py);
      ctx.fillStyle = '#f5f7fa';
      ctx.fillText(label, lx, py);
    }
  }

  pickPoi(e, small = false) {
    const view = small ? this.smallView : this.bigView;
    if (!view || this.pickingLocation) return null;
    const canvas = small ? this.els.small : this.els.big;
    const rect = canvas.getBoundingClientRect();
    const px = (e.clientX - rect.left) * canvas.width / rect.width;
    const py = (e.clientY - rect.top) * canvas.height / rect.height;
    if (!small) {
      const hit = this.pinLabels?.find(({ x, y, w }) =>
        Math.abs(e.clientX - rect.left - x) <= w / 2 && Math.abs(e.clientY - rect.top - y) <= 10);
      if (hit) return hit.poi;
    }
    let best = null, distance = 13 * canvas.width / rect.width;
    for (const poi of small ? this.pois[view.li] ?? [] : this.bigPois(view.li)) {
      const [x, , z] = poi.position;
      const [sx, sy] = toScreen(view, x, z);
      const d = Math.hypot(sx - px, sy - py);
      if (d >= distance) continue;
      best = poi;
      distance = d;
    }
    return best;
  }

  /** Walker dot with a view cone pointing at screen angle `a`. */
  _marker(ctx, px, py, a, k) {
    const R = 26 * k;
    const g = ctx.createRadialGradient(px, py, 0, px, py, R);
    g.addColorStop(0, 'rgba(76,141,255,0.55)');
    g.addColorStop(1, 'rgba(76,141,255,0)');
    ctx.fillStyle = g;
    ctx.beginPath();
    ctx.moveTo(px, py);
    ctx.arc(px, py, R, a - 0.62, a + 0.62);
    ctx.closePath();
    ctx.fill();
    ctx.beginPath();
    ctx.arc(px, py, 4.5 * k, 0, Math.PI * 2);
    ctx.fillStyle = '#4c8dff';
    ctx.fill();
    ctx.lineWidth = 2.2 * k;
    ctx.strokeStyle = '#fff';
    ctx.stroke();
  }

  /** Fit the whole floor again (each time the map opens). */
  resetZoom() {
    this.zoom = 1;
    this.center = null;
  }

  /** Zoom the big map by `factor` about a pointer position, keeping the point under it still. */
  zoomAt(clientX, clientY, factor) {
    const v = this.bigView;
    if (!v) return;
    const next = Math.max(1, Math.min(8, (this.zoom ?? 1) * factor));
    const [x, z] = toWorld(v, ...this._canvasPoint(clientX, clientY));
    const k = (this.zoom ?? 1) / next;
    this.center = [x - (x - this.center[0]) * k, z - (z - this.center[1]) * k];
    this.zoom = next;
  }

  /** Pan the zoomed big map by a pointer movement in CSS pixels. */
  panBy(dx, dy) {
    const v = this.bigView;
    if (!v || !(this.zoom > 1)) return;
    const r = this.els.big.getBoundingClientRect();
    const k = this.els.big.width / r.width;
    const [x0, z0] = toWorld(v, 0, 0), [x1, z1] = toWorld(v, dx * k, dy * k);
    this.center = [this.center[0] - (x1 - x0), this.center[1] - (z1 - z0)];
  }

  _canvasPoint(clientX, clientY) {
    const r = this.els.big.getBoundingClientRect();
    return [(clientX - r.left) * (this.els.big.width / r.width), (clientY - r.top) * (this.els.big.height / r.height)];
  }

  mapPoint(e) {
    return toWorld(this.bigView, ...this._canvasPoint(e.clientX, e.clientY));
  }

  /** Map a pointer event on the big canvas to a walkable world position on the shown level. */
  pick(e) {
    const v = this.bigView;
    if (!v) return null;
    const [x, z] = this.mapPoint(e);
    const { nav } = this;
    const c = nav.col(x);
    const row = nav.row(z);
    if (!(c >= 0 && c < nav.width && row >= 0 && row < nav.depth)) return null;
    const h = this.level(v.li).heights[row * nav.width + c];
    if (Number.isNaN(h)) return null;
    return { x, y: h, z, level: v.li };
  }
}
