const LINE = '#2261b3';
const SELECTED = '#e78314';
const PIN = { places: '#8f3d6b', stairs: '#6a46a7', lifts: '#06776c', markers: '#345e77' };

const distance = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
const sameItem = (a, b) => a?.group === b?.group && a?.index === b?.index;

function segmentDistance(p, a, b) {
  const dx = b[0] - a[0], dy = b[1] - a[1];
  const t = Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy || 1)));
  return distance(p, [a[0] + t * dx, a[1] + t * dy]);
}

function insidePolygon([x, y], points) {
  let inside = false;
  for (let i = 0; i < points.length; i++) {
    const [ax, ay] = points[i], [bx, by] = points[(i + 1) % points.length];
    if ((ay > y) !== (by > y) && x < (bx - ax) * (y - ay) / (by - ay) + ax) inside = !inside;
  }
  return inside;
}

export class PlanCanvas {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.view = null;
  }

  setImage(image) {
    if (image === this.image) return;
    this.image = image;
    this.view = null;
  }

  fit() {
    const { clientWidth: w, clientHeight: h } = this.canvas;
    if (!this.image || !w || !h) return false;
    const { naturalWidth: iw, naturalHeight: ih } = this.image;
    const scale = Math.max(0.001, Math.min((w - 30) / iw, (h - 30) / ih));
    this.view = { x: (w - iw * scale) / 2, y: (h - ih * scale) / 2, scale, fit: scale };
    return true;
  }

  zoom(factor, x = this.canvas.clientWidth / 2, y = this.canvas.clientHeight / 2) {
    if (!this.view) return;
    const v = this.view;
    const scale = Math.max(v.fit * 0.5, Math.min(Math.max(6, v.fit * 16), v.scale * factor));
    v.x = x - (x - v.x) * scale / v.scale;
    v.y = y - (y - v.y) * scale / v.scale;
    v.scale = scale;
  }

  pan(dx, dy) {
    this.view.x += dx;
    this.view.y += dy;
  }

  imagePoint(x, y) {
    const v = this.view;
    return [(x - v.x) / v.scale, (y - v.y) / v.scale];
  }

  onImage([x, y]) {
    return x >= 0 && y >= 0 && x <= this.image.naturalWidth && y <= this.image.naturalHeight;
  }

  pick(floor, p, selection) {
    const radius = 10 / this.view.scale;
    const selected = selection && floor[selection.group][selection.index];
    if (selected?.points) {
      const vertex = selected.points.findIndex((at) => distance(p, at) <= radius);
      if (vertex >= 0) return { ...selection, part: vertex };
    }
    for (const group of Object.keys(PIN)) {
      const items = floor[group];
      for (let index = items.length - 1; index >= 0; index--) {
        const { at, door } = items[index];
        if (distance(p, door ?? at) <= radius) return { group, index, part: door ? 'door' : 'at' };
        if (door && distance(p, at) <= radius) return { group, index, part: 'at' };
      }
    }
    for (let index = floor.walkable.length - 1; index >= 0; index--) {
      const { points, kind, width_m } = floor.walkable[index];
      const isArea = kind === 'area';
      const width = isArea ? radius : Math.max(radius, width_m / floor.metres_per_unit / 2);
      if ((isArea && insidePolygon(p, points)) ||
        points.some((a, i) => (isArea || i < points.length - 1) && segmentDistance(p, a, points[(i + 1) % points.length]) <= width)) {
        return { group: 'walkable', index };
      }
    }
    return null;
  }

  draw(floor, selection, { tool, points, cursor, name }) {
    if (!this.image || (!this.view && !this.fit())) return;
    const { canvas, ctx, view: v } = this;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const width = Math.round(canvas.clientWidth * dpr), height = Math.round(canvas.clientHeight * dpr);
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width / dpr, height / dpr);
    const toScreen = ([x, y]) => [v.x + x * v.scale, v.y + y * v.scale];
    ctx.drawImage(this.image, v.x, v.y, this.image.naturalWidth * v.scale, this.image.naturalHeight * v.scale);
    ctx.lineCap = ctx.lineJoin = 'round';
    for (const [index, shape] of floor.walkable.entries()) {
      const active = sameItem(selection, { group: 'walkable', index });
      const polyline = shape.points.map(toScreen);
      const corridor = shape.kind === 'corridor';
      const width = corridor ? shape.width_m / floor.metres_per_unit * v.scale : 0;
      this.trace(polyline, active ? SELECTED : LINE, !corridor, width);
      if (active) for (const p of polyline) this.dot(p, SELECTED, 4);
    }
    for (const [group, color] of Object.entries(PIN)) {
      for (const [index, item] of floor[group].entries()) {
        const active = sameItem(selection, { group, index });
        const pin = active ? SELECTED : color;
        const main = toScreen(item.door ?? item.at);
        if (item.door && distance(item.door, item.at) > 0) {
          const centre = toScreen(item.at);
          this.trace([main, centre], pin);
          this.dot(centre, pin, 3);
        }
        this.dot(main, pin, active ? 6 : 4);
        if (active || !item.name) this.label(main, item.name ?? item.id, pin);
      }
    }
    if (points.length) {
      const preview = cursor ? [...points, cursor] : points;
      this.trace(preview.map(toScreen), tool === 'scale' ? SELECTED : LINE, tool === 'area' && preview.length > 2);
      for (const at of points) this.dot(toScreen(at), tool === 'scale' ? SELECTED : LINE, 4);
    } else if (cursor && name) {
      this.dot(toScreen(cursor), PIN.places, 5);
      this.label(toScreen(cursor), name, PIN.places);
    }
  }

  trace(points, color, close = false, width = 0) {
    const { ctx } = this;
    ctx.beginPath();
    ctx.moveTo(...points[0]);
    for (const p of points.slice(1)) ctx.lineTo(...p);
    if (close) {
      ctx.closePath();
      ctx.fillStyle = color + '38';
      ctx.fill();
    }
    if (width > 2) {
      ctx.strokeStyle = color + '38';
      ctx.lineWidth = width;
      ctx.stroke();
    }
    ctx.strokeStyle = 'rgba(255, 255, 255, .9)';
    ctx.lineWidth = 4;
    ctx.stroke();
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.stroke();
  }

  dot([x, y], color, radius) {
    const { ctx } = this;
    ctx.beginPath();
    ctx.arc(x, y, radius, 0, Math.PI * 2);
    ctx.fillStyle = color;
    ctx.fill();
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = '#fff';
    ctx.stroke();
  }

  label([x, y], name, color) {
    const { ctx } = this;
    ctx.font = '600 12px system-ui';
    ctx.textBaseline = 'middle';
    ctx.lineWidth = 3;
    ctx.strokeStyle = '#fff';
    ctx.strokeText(name, x + 9, y);
    ctx.fillStyle = color;
    ctx.fillText(name, x + 9, y);
  }
}
