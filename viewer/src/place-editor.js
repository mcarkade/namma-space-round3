import { bindMapInput } from './map-input.js';
import { drawLabels, toScreen } from './minimap.js';
import { doorChecked, mapPin, missingPlaces, placeName, validPoi, walkablePin } from './pois.js';
import { $ } from './ui.js';

const newId = () => globalThis.crypto?.randomUUID?.() ?? `poi-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const blank = (name = '') => ({ id: newId(), name, category: 'room', aliases: [], position: null, floor: null });
const button = (text, click) => {
  const b = document.createElement('button');
  b.type = 'button';
  b.textContent = text;
  b.addEventListener('click', click);
  return b;
};

export class PlaceEditor {
  constructor(ui, mapFloor) {
    this.ui = ui;
    this.way = ui.wayfinding;
    this.store = ui.store;
    this.mapFloor = mapFloor;
    this.select = $('poi-select');
    this.map = this.way.minimap.editorView($('poi-map'));
    this.map.labels = false;
    this.planChecks = new Set();
    this.placeNames = [];
    this.suggestions = [];
    this.history = [];
    this.suggestionKey = `${this.store.key}:reviewed-suggestions`;
    this.reviewed = new Set();
    try {
      const saved = JSON.parse(this.store.storage()?.getItem(this.suggestionKey) ?? '[]');
      if (Array.isArray(saved)) this.reviewed = new Set(saved);
    } catch { /* Review still works for this visit. */ }

    for (const id of ['open-editor', 'pause-editor', 'map-editor']) $(id).addEventListener('click', () => this.open());
    $('poi-edit').addEventListener('click', () => this.open(ui.poi));
    $('search-edit').addEventListener('click', () => this.open(ui.results[ui.selected]?.poi));
    $('poi-new').addEventListener('click', () => this.floor === this.feet?.floor
      ? this.edit({ ...blank(), ...this.feet }, { fresh: true })
      : this.edit(blank(), { fresh: true, floor: this.floor }));
    this.select.addEventListener('change', () => this.edit(this.items.find((p) => p.id === this.select.value)));
    $('poi-move').addEventListener('click', () => this.place(this.feet));
    $('poi-aim-move').addEventListener('click', () => this.place(this.aim));
    $('poi-visit').addEventListener('click', () => ui.go(this.draft, true));
    $('poi-form').addEventListener('input', (event) => {
      this.draft.name = $('poi-name').value;
      this.draft.category = $('poi-category').value;
      if (event.target === $('poi-name')) $('poi-checked').checked = doorChecked(this.draft);
      this.setDirty(true);
      this.updateLocation();
      this.draw();
    });
    $('poi-form').addEventListener('submit', (e) => {
      e.preventDefault();
      this.save();
    });
    $('poi-delete').addEventListener('click', () => {
      this.change(() => this.store.remove(this.draft.id));
      this.refresh();
      ui.status('Place deleted. Undo to restore it.');
    });
    $('poi-cancel').addEventListener('click', () => {
      this.edit();
      this.select.focus();
    });
    $('poi-add-names').addEventListener('click', () => this.pasteNames());
    $('poi-import').addEventListener('click', () => $('poi-file').click());
    $('poi-file').addEventListener('change', (e) => {
      const [file] = e.target.files;
      e.target.value = '';
      if (file) this.import(file);
    });
    $('poi-export').addEventListener('click', () => this.export());
    $('poi-undo').addEventListener('click', () => this.undo());
    $('poi-reset').addEventListener('click', () => {
      this.change(() => this.store.replaceEdits(new Map()));
      this.refresh();
      ui.status('Using the site list. Undo to recover your draft.');
    });
    $('poi-path').textContent = `scenes/${this.store.sceneId}/pois.json`;
    $('poi-floors').hidden = this.way.floors.length < 2;
    $('poi-floors').replaceChildren(...this.way.floors.map(({ name }, i) => button(name, () => {
      this.setFloor(i);
      this.draw();
    })));
    $('poi-plan').addEventListener('change', (e) => {
      this.map.showPlan = e.target.checked;
      this.map.resetZoom();
      this.draw();
    });
    $('poi-measure').addEventListener('click', () => {
      this.ruler = this.ruler ? null : [];
      this.setFloor(this.floor);
      this.draw();
    });
    for (const [id, k] of [['poi-zoom-in', 1.6], ['poi-zoom-out', 1 / 1.6], ['poi-fit', 0]]) {
      $(id).addEventListener('click', () => {
        const r = $('poi-map').getBoundingClientRect();
        if (k) this.map.zoomAt(r.left + r.width / 2, r.top + r.height / 2, k);
        else this.map.resetZoom();
        this.draw();
      });
    }
    bindMapInput(this.map, () => this.draw(), (e) => this.pick(e), (...args) => this.drag(...args));
    $('poi-map').addEventListener('mousemove', (e) => {
      $('poi-map').classList.toggle('over-pin', Boolean(this.labelAt(e) || this.map.pickPoi(e)));
    });
    new ResizeObserver(() => this.draw()).observe($('poi-map'));
  }

  get visible() { return this.ui.open && this.ui.mode === 'edit'; }
  floorName(i) { return this.way.floors[i]?.name ?? 'Unknown floor'; }
  walkable(p) { return walkablePin(this.way.nav, this.way.floors, p); }
  flagged(p) { return this.planChecks.has(p.id) || Boolean(p.capture_mark); }

  open(poi) {
    const height = this.way.player.pos.y;
    this.feet = this.map.levelAt(height) == null ? null : this.way.atFeet();
    this.aim = this.way.crosshairFloor();
    this.ui.show('edit', 'Edit places');
    this.map.resetZoom();
    this.floor = this.mapFloor() ?? this.way.minimap.playerLevel(height);
    this.refresh(poi?.id, false);
    (poi ? $('poi-name') : this.select).focus();
  }

  setFloor(level) {
    if (!this.way.floors[level]) level = this.floor;
    if (level !== this.floor) {
      this.map.resetZoom();
      this.ruler = null;
    }
    this.floor = level;
    $('poi-measure').setAttribute('aria-pressed', String(Boolean(this.ruler)));
    $('poi-measure').textContent = this.ruler ? 'Done' : 'Measure';
    $('poi-map').classList.toggle('measuring', Boolean(this.ruler));
    for (const [i, tab] of [...$('poi-floors').children].entries()) {
      tab.setAttribute('aria-pressed', String(i === level));
      tab.disabled = this.requiredFloor != null && i !== this.requiredFloor;
    }
    const here = this.feet?.floor === level;
    $('poi-new').textContent = here ? 'Add at my feet' : 'Add on map';
    $('poi-here').textContent = this.floorName(level);
    $('poi-move').hidden = !here;
    $('poi-aim-move').hidden = this.aim?.floor !== level;
    $('poi-map-help').textContent = this.draft
      ? `Select a spot on ${this.floorName(level)} to ${this.draft.position ? 'move' : 'place'} the pin. Save to keep it.`
      : 'Select open floor to add a place. Select a pin to edit it or drag it to move.';
  }

  draw() {
    if (!this.visible || !$('poi-map').clientWidth) return;
    $('poi-plan-toggle').hidden = !this.map.planImages.has(this.floor);
    $('poi-zoom-out').disabled = $('poi-fit').disabled = this.map.zoom === 1;
    $('poi-zoom-in').disabled = this.map.zoom === 8;
    if (this.ruler) {
      this.map.setPois([]);
      this.labels = [];
      this.map.drawBig(this.way.player, this.floor);
      this.drawRuler();
      return;
    }
    const pin = this.preview ?? this.draft;
    const others = this.way.placed.filter((p) => p.id !== pin?.id);
    // An existing label can cover the opposite door. Keep its dot as a reference while placing a name.
    this.map.pickingLocation = Boolean(pin && !pin.position);
    this.map.setPois(pin?.position ? [pin, ...others] : others);
    this.map.drawBig(this.way.player, this.floor);
    this.labels = this.map.pickingLocation ? [] : drawLabels(this.map, pin, this.suggestion);
  }

  drawRuler() {
    const [a, b] = this.ruler;
    const help = $('poi-map-help');
    const text = b ? `${Math.hypot(a[0] - b[0], a[1] - b[1]).toFixed(2)} m across the map. Select a new starting point to repeat.`
      : a ? 'Select the other end of the measured span.' : 'Select the first endpoint on the map. Zoom in for precision.';
    if (help.textContent !== text) help.textContent = text;
    if (!a) return;
    const { big: ctx, bigView } = this.map;
    const dpr = ctx.canvas.width / ctx.canvas.clientWidth;
    const points = this.ruler.map((point) => toScreen(bigView, ...point));
    ctx.save();
    ctx.strokeStyle = '#152b38';
    ctx.fillStyle = '#ffdb77';
    if (b) {
      ctx.beginPath();
      ctx.moveTo(...points[0]);
      ctx.lineTo(...points[1]);
      ctx.lineWidth = 5 * dpr;
      ctx.stroke();
      ctx.strokeStyle = ctx.fillStyle;
      ctx.lineWidth = 2 * dpr;
      ctx.stroke();
    }
    ctx.strokeStyle = '#152b38';
    ctx.lineWidth = 2 * dpr;
    for (const [x, y] of points) {
      ctx.beginPath();
      ctx.arc(x, y, 5 * dpr, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    }
    ctx.restore();
  }

  labelAt(e) {
    const r = $('poi-map').getBoundingClientRect();
    return this.labels?.find(({ x, y, w }) =>
      Math.abs(e.clientX - r.left - x) <= w / 2 && Math.abs(e.clientY - r.top - y) <= 10)?.poi;
  }

  pick(e) {
    if (this.ruler) {
      if (this.ruler.length === 2) this.ruler = [];
      this.ruler.push(this.map.mapPoint(e));
      this.draw();
      return;
    }
    const poi = this.labelAt(e) ?? this.map.pickPoi(e);
    if (poi) {
      if (poi.id !== this.draft?.id && this.canLeave()) this.edit(poi);
      return;
    }
    const pin = mapPin(this.way.nav, this.way.floors, this.map.pick(e));
    if (!pin) return this.ui.status('Choose open floor with room to stand. Zoom in for a closer look.');
    if (this.draft) this.place(pin);
    else this.edit({ ...blank(), ...pin }, { fresh: true });
  }

  drag(poi, e, phase) {
    this.preview = null;
    if (phase === 'cancel') return this.draw();
    if (poi.id !== this.draft?.id && !this.canLeave()) return;
    const pin = mapPin(this.way.nav, this.way.floors, this.map.pick(e));
    if (phase === 'drag' && pin) this.preview = { ...poi, ...pin };
    this.draw();
    if (phase !== 'drop') return;
    if (!pin) return this.ui.status('Pin unchanged. Drop it on open floor with room to stand.');
    if (poi.id !== this.draft?.id) this.edit(poi);
    this.place(pin);
  }

  canLeave() {
    if (this.dirty) this.ui.status('Save or cancel this place first.');
    return !this.dirty;
  }

  setDirty(dirty) {
    if (dirty && !this.dirty) this.ui.status('');
    this.dirty = dirty;
    for (const id of ['poi-select', 'poi-import', 'poi-export', 'poi-add-names', 'poi-reset']) $(id).disabled = dirty;
    $('poi-undo').disabled = dirty || !this.history.length;
    $('poi-new').disabled = dirty;
    $('poi-visit').hidden = dirty || !this.draft?.position || !this.way.floors[this.draft.floor];
    $('poi-cancel').textContent = dirty ? 'Cancel' : 'Done';
    $('poi-delete').hidden = dirty || !this.draft;
    $('poi-save').disabled = !dirty;
  }

  edit(poi, { fresh = false, suggestion = null, floor = null } = {}) {
    this.ui.status('');
    this.ruler = null;
    this.draft = poi ? { ...poi } : null;
    this.requiredFloor = floor;
    this.suggestion = suggestion;
    this.select.value = fresh ? '' : poi?.id ?? '';
    $('poi-form').hidden = !poi;
    this.setDirty(fresh || Boolean(suggestion) || floor != null);
    this.setFloor(floor ?? poi?.floor ?? this.floor);
    if (poi) {
      $('poi-name').value = poi.name;
      $('poi-category').value = poi.category;
      $('poi-aliases').value = poi.aliases.join(', ');
      $('poi-checked').checked = doorChecked(poi);
      if (this.map.zoom > 1 && poi.position && this.walkable(poi)) {
        const [x, , z] = poi.position;
        const [px, py] = toScreen(this.map.bigView, x, z);
        const { width, height } = this.map.big.canvas;
        if (px < 0 || px > width || py < 0 || py > height) this.map.center = [x, z];
      }
      this.updateLocation();
      if (fresh || suggestion) $('poi-name').focus({ preventScroll: true });
    }
    $('poi-panel').scrollTop = 0;
    this.draw();
  }

  place(pin) {
    if (!pin || !this.draft) return;
    Object.assign(this.draft, pin);
    $('poi-checked').checked = doorChecked(this.draft);
    this.setDirty(true);
    this.setFloor(pin.floor);
    this.updateLocation();
    this.draw();
    this.ui.status(`Moved to ${this.floorName(pin.floor)}. Save to keep this location.`);
  }

  updateLocation() {
    const { position, floor, name } = this.draft;
    $('poi-location').textContent = position
      ? `${this.floorName(floor)} · ${position[0].toFixed(2)}, ${position[2].toFixed(2)} m`
      : 'Unplaced. Select open floor on the map.';
    const valid = this.walkable(this.draft);
    $('poi-confirm').hidden = !valid || !this.flagged(this.draft);
    const confirming = !$('poi-confirm').hidden && $('poi-checked').checked;
    $('poi-save').textContent = this.suggestion ? 'Save reviewed place' : confirming && this.dirty ? 'Save as checked' : 'Save place';
    let note = '';
    if (this.suggestion) {
      const source = { sign: 'Sign reading', object: 'Object detection', capture_mark: 'Capture mark' }[this.suggestion.source];
      note = `${source ?? 'Suggestion'}. Check the name and door before saving.`;
      if (this.items.some((p) => p.position && p.floor === floor && placeName(p.name) === placeName(name))) {
        note += ' There is another pin with this name on this floor.';
      }
    } else if (this.flagged(this.draft) && !confirming) {
      note = this.draft.capture_mark ? 'This pin came from a capture mark.' : 'The floor plan may have placed this door incorrectly.';
    }
    if (position && !valid) note = 'This location is off the walkable map. Choose an entrance on the correct floor.';
    $('poi-review').hidden = !note;
    $('poi-review').textContent = note;
  }

  save() {
    const name = $('poi-name').value.trim();
    if (!name) {
      this.ui.status('Enter a place name.');
      $('poi-name').focus();
      return;
    }
    if ((this.requiredFloor != null && this.draft.floor !== this.requiredFloor) ||
        (this.draft.position && !this.walkable(this.draft))) {
      this.ui.status(`Select a walkable spot on ${this.floorName(this.requiredFloor ?? this.floor)}.`);
      return;
    }
    const poi = {
      ...this.draft, name, category: $('poi-category').value,
      aliases: $('poi-aliases').value === this.draft.aliases.join(', ') ? this.draft.aliases
        : $('poi-aliases').value.split(',').map((a) => a.trim()).filter(Boolean),
    };
    if (this.flagged(poi)) {
      if ($('poi-checked').checked && poi.position) {
        poi.door_review = { name, floor: poi.floor, position: [...poi.position], capture_mark: poi.capture_mark };
      } else delete poi.door_review;
    }
    if (this.suggestion) poi.reviewed_suggestion = { id: this.suggestion.id, source: this.suggestion.source };
    this.change(() => this.store.put(poi));
    this.refresh(poi.id);
    let saved = poi.position ? `Saved ${name} on ${this.floorName(poi.floor)}.` : `Saved ${name} without a location.`;
    if (this.checks.includes(poi)) saved += ' This door still needs checking.';
    this.ui.status(this.store.persisted ? saved : 'Saved for this tab only. Export before closing or reloading.');
  }

  change(apply) {
    const before = { edits: new Map(this.store.edits), reviewed: new Set(this.reviewed), floor: this.floor };
    apply();
    this.history.push(before);
    if (this.history.length > 50) this.history.shift();
  }

  undo() {
    const previous = this.history.pop();
    if (!previous) return;
    this.store.replaceEdits(previous.edits);
    this.reviewed = previous.reviewed;
    this.saveReview();
    this.setFloor(previous.floor);
    this.refresh();
    this.ui.status('Undid the last change.');
  }

  refresh(id, changed = true) {
    if (changed) {
      this.way.refreshPois();
      this.ui.onPlacesChanged();
    }
    this.items = this.store.list().sort((a, b) =>
      (a.floor ?? -1) - (b.floor ?? -1) || a.name.localeCompare(b.name, undefined, { numeric: true }));
    const options = this.items.map((p) => new Option(
      `${p.name} (${p.position ? this.floorName(p.floor) : 'Unplaced'})`, p.id));
    this.select.replaceChildren(new Option('Choose a place', ''), ...options);
    const unplaced = this.items.filter((p) => !p.position).length;
    $('poi-count').textContent = `${this.way.placed.length} placed${unplaced ? ` · ${unplaced} unplaced` : ''}`;
    this.edit(this.items.find((p) => p.id === id));
    this.renderLists();
    $('poi-reset').hidden = !this.store.edits.size;
    $('poi-local').classList.toggle('warning', !this.store.persisted);
    $('poi-local').textContent = this.store.persisted
      ? this.store.edits.size ? 'Draft saved in this browser only.' : 'Edits stay in this browser.'
      : 'Storage unavailable. Export before reloading or closing this tab.';
  }

  setPlaceNames(items) {
    this.placeNames = items.filter((p) => typeof p?.name === 'string' && p.name.trim() &&
      Number.isInteger(p.floor) && this.way.floors[p.floor]);
    this.renderLists();
  }

  setSuggestions(items) {
    this.suggestions = items.filter((p) => validPoi(p) && p.position && this.way.floors[p.floor]);
    this.renderLists();
  }

  setPlanChecks(ids) {
    this.planChecks = new Set(ids);
    if (this.visible && this.draft) this.updateLocation();
    this.renderLists();
  }

  renderLists() {
    if (!this.visible) return;
    const rows = (id, title, items, render) => {
      const panel = $(id);
      panel.hidden = !items.length;
      panel.querySelector('summary').textContent = `${title} (${items.length})`;
      panel.querySelector('ul').replaceChildren(...items.map((p) => {
        const row = document.createElement('li');
        row.append(...render(p));
        return row;
      }));
    };
    const label = (p) => `${p.name} · ${this.floorName(p.floor)}`;
    this.missing = missingPlaces(this.placeNames, this.items);
    rows('poi-missing', 'Still to place', this.missing, (p) => [button(label(p), () => {
      if (!this.canLeave()) return;
      const draft = this.unplaced(p.name);
      this.edit(draft ?? blank(p.name), { fresh: !draft, floor: p.floor });
    })]);
    this.checks = this.items.filter((p) => p.position && (!this.walkable(p) || (this.flagged(p) && !doorChecked(p))));
    rows('poi-checks', 'Doors to check', this.checks, (p) => [
      button(`${label(p)} · ${!this.walkable(p) ? 'Move to open floor' : p.capture_mark ? 'Capture mark' : 'Check plan fit'}`, () => {
        if (this.canLeave()) this.edit(p);
      }),
    ]);
    const ready = this.suggestions.filter((p) => !this.reviewed.has(p.id) && !this.items.some((other) =>
      other.id === p.id || other.reviewed_suggestion?.id === p.id ||
      (other.position && other.floor === p.floor && placeName(other.name) === placeName(p.name) &&
      Math.hypot(other.position[0] - p.position[0], other.position[2] - p.position[2]) < 1)));
    rows('poi-suggestions', 'Unconfirmed suggestions', ready, (p) => {
      const visit = button(label(p), () => { if (this.canLeave()) this.ui.go(p, true); });
      visit.title = 'View in 3D';
      const review = button('Review', () => { if (this.canLeave()) this.reviewDraft(p); });
      const dismiss = button('Dismiss', () => {
        if (!this.canLeave()) return;
        this.change(() => this.review(p.id));
        this.renderLists();
        $('poi-undo').disabled = false;
        this.ui.status('Suggestion dismissed. Undo to restore it.');
      });
      review.setAttribute('aria-description', label(p));
      dismiss.setAttribute('aria-description', label(p));
      const tools = [visit, review, dismiss];
      if (p.source === 'capture_mark' && typeof p.thumbnail === 'string' && p.thumbnail.startsWith('data:image/jpeg;base64,')) {
        const image = document.createElement('img');
        image.src = p.thumbnail;
        image.alt = 'Frame at the place mark';
        image.loading = 'lazy';
        tools.unshift(image);
      }
      return tools;
    });
  }

  unplaced(name) {
    const matches = this.items.filter((p) => !p.position && placeName(p.name) === placeName(name));
    return matches.length === 1 ? matches[0] : null;
  }

  reviewDraft(suggestion) {
    const { id, name, category, aliases, position, floor, source } = suggestion;
    const existing = this.unplaced(name);
    const proposed = existing ?? { id, name: source === 'capture_mark' && /^Place mark \d+$/.test(name) ? '' : name, category, aliases };
    this.edit({ ...proposed, position, floor }, { fresh: !existing, suggestion });
  }

  review(id) {
    this.reviewed.add(id);
    this.saveReview();
  }

  saveReview() {
    try {
      this.store.storage()?.setItem(this.suggestionKey, JSON.stringify([...this.reviewed]));
    } catch { /* Keep the review for this visit. */ }
  }

  pasteNames() {
    const input = $('poi-names');
    const names = input.value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    if (!names.length) return this.ui.status('Paste at least one place name.');
    const pois = names.map(blank);
    this.change(() => this.store.putAll(pois));
    input.value = '';
    $('poi-paste').open = false;
    this.refresh(pois[0].id);
    this.ui.status(`Added ${names.length} unplaced ${names.length === 1 ? 'name' : 'names'}.`);
  }

  async import(file) {
    try {
      const json = await file.text();
      if (!this.visible || !this.canLeave()) return;
      this.change(() => this.store.import(json, this.way.floors));
      this.refresh();
      this.ui.status('Imported places.');
    } catch (error) {
      this.ui.status(error instanceof SyntaxError ? 'Choose a valid pois.json file.' : error.message);
    }
  }

  export() {
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([this.store.export()], { type: 'application/json' }));
    link.download = 'pois.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    const unplaced = this.items.filter((p) => !p.position).length;
    const notes = [`${this.way.placed.length} placed`];
    if (unplaced) notes.push(`${unplaced} unplaced`);
    if (this.missing.length) notes.push(`${this.missing.length} survey names still to place`);
    if (this.checks.length) notes.push(`${this.checks.length} to check`);
    this.ui.status(`Exported pois.json with ${notes.join(', ')}. Replace ${$('poi-path').textContent} and reload the visitor map.`);
  }
}
