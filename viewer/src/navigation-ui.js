import { PlaceEditor } from './place-editor.js';
import { placePhoto, searchPois } from './pois.js';
import { searchAcrossDoors } from './transfers.js';
import { $ } from './ui.js';

export function metres(distance) {
  return distance < 10 ? `${distance.toFixed(1)} m` : `${Math.round(distance)} m`;
}

/** The viewer URL for a scene opened with directions to one place; other query parameters are dropped. */
export function placeLink(href, sceneId, poiId) {
  const url = new URL(href);
  url.search = '';
  url.hash = '';
  url.searchParams.set('scene', sceneId);
  url.searchParams.set('poi', poiId);
  return url.toString();
}

// A phone scanning the laptop's localhost URL would try to open itself.
export function canShareQr({ protocol, hostname }) {
  return protocol === 'https:' && hostname.includes('.') &&
    !/(^|\.)(localhost|local)\.?$|^\d+\.\d+\.\d+\.\d+$/.test(hostname);
}

/** A place's optional one-line description, or '' when it has none. */
export function placeDescription(poi) {
  return typeof poi?.description === 'string' ? poi.description.trim() : '';
}

export class NavigationUi {
  constructor(wayfinding, { edit, mapFloor, suspend, resume, dismiss, onPlacesChanged, onCross }) {
    this.wayfinding = wayfinding;
    this.store = wayfinding.store;
    this.suspend = suspend;
    this.resume = resume;
    this.dismiss = dismiss;
    this.onPlacesChanged = onPlacesChanged;
    this.onCross = onCross;
    this.dialog = $('place-dialog');
    this.query = $('place-query');
    this.resultsEl = $('place-results');
    if (edit) this.editor = new PlaceEditor(this, mapFloor);

    this.dialog.addEventListener('cancel', (e) => {
      e.preventDefault();
      this.close();
    });
    $('place-close').addEventListener('click', () => this.close());
    for (const id of ['open-search', 'pause-search']) $(id).addEventListener('click', () => this.openSearch());
    for (const [id, jump] of [['search-route', false], ['search-jump', true], ['poi-route', false], ['poi-jump', true]]) {
      $(id).addEventListener('click', () => this.go(this.mode === 'info' ? this.poi : this.results[this.selected]?.poi, jump));
    }
    for (const id of ['search-lift', 'poi-lift']) {
      $(id).addEventListener('click', () => {
        const goal = this.mode === 'info' ? this.poi : this.results[this.selected]?.poi;
        if (!goal) return;
        this.close(true);
        this.wayfinding.viaLift(goal).catch(() => {
          this.wayfinding.clear();
          this.openInfo(goal);
          this.status('Could not check both lift stops. Try Directions.');
        });
      });
    }
    this.wayfinding.onTransfer = (leg) => this.openTransfer(leg);
    this.dialog.addEventListener('keydown', (e) => {
      if (e.code !== 'KeyE' || e.repeat || this.mode !== 'transfer' || e.target.matches('input, textarea')) return;
      e.preventDefault();
      $('transfer-continue').click();
    });
    $('transfer-cancel').addEventListener('click', () => {
      this.wayfinding.clear();
      this.close();
    });
    $('poi-link').addEventListener('click', () => this.copyLink(this.poi));
    $('poi-qr').addEventListener('click', () => this.toggleQr(this.poi));
    $('place-photo').onload = () => { $('place-photo').hidden = false; };
    this.query.addEventListener('input', () => this.renderSearch());
    this.resultsEl.addEventListener('scroll', () => {
      const list = this.resultsEl;
      if (this.mode === 'search' && list.scrollTop + list.clientHeight >= list.scrollHeight - 120) this.appendResults();
    });
    this.query.addEventListener('keydown', (e) => {
      if (e.isComposing || !this.results.length) return;
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        const next = this.selected + (e.key === 'ArrowDown' ? 1 : -1);
        this.selectResult(Math.max(0, Math.min(this.results.length - 1, next)), true);
      } else if (e.key === 'Enter') {
        e.preventDefault();
        this.go(this.results[this.selected].poi, false);
      }
    });
  }

  get open() { return this.dialog.open; }

  show(mode, title) {
    this.mode = mode;
    this.dialog.classList.toggle('editing', mode === 'edit');
    $('place-title').textContent = title;
    for (const panel of ['search', 'info', 'edit', 'transfer']) $(`place-${panel}`).hidden = panel !== mode;
    this.status('');
    if (!this.open) {
      // Make the dialog active before exiting pointer lock.
      this.dialog.showModal();
      this.suspend();
    }
  }

  close(play = false) {
    if (!this.open || (this.mode === 'edit' && !this.editor.canLeave())) return;
    this.dialog.close();
    if (play) this.resume();
    else this.dismiss();
  }

  status(message) {
    $('place-status').textContent = message;
    $('place-status').hidden = !message;
  }

  openSearch() {
    this.show('search', 'Search places');
    this.query.value = '';
    this.renderSearch();
    this.query.focus();
  }

  openInfo(poi) {
    this.poi = poi;
    const player = this.wayfinding.player.pos;
    const [x, y, z] = poi.position;
    const distance = metres(Math.hypot(x - player.x, y - player.y, z - player.z));
    const floor = this.wayfinding.floorName(poi.floor);
    this.show('info', poi.name);
    const description = placeDescription(poi);
    $('place-desc').textContent = description;
    $('place-desc').hidden = !description;
    $('place-meta').textContent = `${poi.category} · ${floor} · ${distance} in a straight line`;
    const photo = $('place-photo');
    const src = placePhoto(this.store.sceneId, poi.photo);
    photo.hidden = true;
    photo.alt = poi.name;
    if (src) photo.src = src;
    else photo.removeAttribute('src');
    const shareable = this.store.isPublished(poi.id);
    $('poi-qr').hidden = !shareable || !canShareQr(location);
    $('place-qr').hidden = true;
    $('poi-qr').setAttribute('aria-expanded', 'false');
    $('poi-link').disabled = !shareable;
    $('poi-link').title = shareable ? '' : 'Only published places can be shared. Export and publish pois.json first.';
    $('poi-lift').hidden = !this.wayfinding.liftsTo(poi).length;
    $('poi-route').focus();
  }

  async toggleQr(poi) {
    const panel = $('place-qr');
    if (panel.hidden) {
      try {
        const { renderSVG } = await import('uqr');
        if (!this.open || this.mode !== 'info' || this.poi !== poi) return;
        const link = placeLink(location.href, this.store.sceneId, poi.id);
        const svg = renderSVG(link, { border: 4, ecc: 'M' });
        panel.querySelector('img').src = `data:image/svg+xml,${encodeURIComponent(svg)}`;
      } catch {
        this.status('Could not show a QR code. Use Copy link instead.');
        return;
      }
    }
    panel.hidden = !panel.hidden;
    $('poi-qr').setAttribute('aria-expanded', String(!panel.hidden));
  }

  /** Copy a link that opens this scene with directions to the place. */
  async copyLink(poi) {
    if (!poi) return;
    const url = placeLink(location.href, this.store.sceneId, poi.id);
    try {
      await navigator.clipboard.writeText(url);
      this.status('Link copied. It opens this place with directions from the entrance.');
    } catch {
      this.status(`Copy this link: ${url}`);
    }
  }

  renderSearch() {
    const { placed, floors, player, doors } = this.wayfinding;
    const local = searchPois(placed, this.query.value, floors, player.pos);
    this.results = searchAcrossDoors(local, doors, this.query.value);
    this.resultsEl.replaceChildren();
    this.appendResults();
    $('place-empty').hidden = this.results.length > 0;
    $('search-route').disabled = $('search-jump').disabled = this.results.length === 0;
    this.selectResult(this.results.length ? 0 : -1);
    this.resultsEl.scrollTop = 0;
  }

  appendResults() {
    const start = this.resultsEl.childElementCount;
    const page = this.results.slice(start, start + 40);
    this.resultsEl.append(...page.map(({ poi, floor, distance, via }, offset) => {
      const i = start + offset;
      const option = document.createElement('div');
      option.id = `place-result-${i}`;
      option.setAttribute('role', 'option');
      option.setAttribute('aria-selected', 'false');
      option.setAttribute('aria-posinset', i + 1);
      option.setAttribute('aria-setsize', this.results.length);
      const name = document.createElement('strong');
      name.textContent = poi.name;
      const meta = document.createElement('small');
      meta.textContent = via ? `${floor} · via ${via.name}` : `${poi.category} · ${floor} · ${metres(distance)} direct`;
      option.append(name, meta);
      const description = placeDescription(poi);
      if (description) {
        const line = document.createElement('small');
        line.className = 'description';
        line.textContent = description;
        option.append(line);
      }
      option.addEventListener('click', () => {
        this.selectResult(i);
        this.query.focus();
      });
      return option;
    }));
  }

  selectResult(index, scroll = false) {
    if (index >= this.resultsEl.childElementCount) this.appendResults();
    this.resultsEl.children[this.selected]?.setAttribute('aria-selected', 'false');
    this.selected = index;
    const result = this.results[index];
    $('search-edit').disabled = index < 0 || !!result?.via;
    $('search-jump').hidden = !!result?.via;
    $('search-lift').hidden = !!result?.via || !this.wayfinding.liftsTo(result?.poi).length;
    const row = this.resultsEl.children[index];
    row?.setAttribute('aria-selected', 'true');
    if (row) this.query.setAttribute('aria-activedescendant', row.id);
    else this.query.removeAttribute('aria-activedescendant');
    if (scroll) row?.scrollIntoView({ block: 'nearest' });
  }

  go(poi, jump) {
    if (!poi) return;
    const via = this.mode === 'search' && this.results[this.selected]?.via;
    if (via) {
      const leg = this.wayfinding.transferFor(via, poi);
      if (!leg) return this.status('The connecting door is unavailable.');
      this.close(true);
      this.wayfinding.directions(via, performance.now(), leg);
      return;
    }
    if (jump && !this.wayfinding.jump(poi)) {
      this.status('There is nowhere to stand near this place on its floor.');
      return;
    }
    this.close(true);
    if (!jump) this.wayfinding.directions(poi);
  }

  crossDoor() {
    const door = this.wayfinding.nearbyDoor();
    if (!door) return;
    const pending = this.wayfinding.pendingDoor;
    this.openScene(pending?.via === door.via ? pending.leg : this.wayfinding.transferFor(door.via));
  }

  async openScene(leg) {
    if (this.crossing) return;
    this.crossing = true;
    const url = new URL(leg.href, location.href);
    const current = new URLSearchParams(location.search);
    for (const [key, value] of [['lock', '0'], ['debug', '1'], ['preload', '0'], ['lod', '0'], ['power', 'low']]) {
      if (current.get(key) === value) url.searchParams.set(key, value);
    }
    if (leg.doorway) await this.onCross(leg);
    location.assign(url.href);
  }

  openTransfer(leg) {
    this.show('transfer', leg.instruction);
    let note;
    if (leg.doorway) {
      note = leg.goal ? `Continue through this door for directions to ${leg.goal.name}.`
        : 'Continue through this door to explore the other side.';
    } else if (leg.href) {
      note = 'This passage is outside the captured area. Open the next scene when you reach its entrance.';
    } else {
      note = `Continue from the lift exit toward ${leg.goal.name}. If using AR, align again on that floor.`;
    }
    $('transfer-note').textContent = note;
    $('transfer-cancel').hidden = !leg.doorway || !leg.goal;
    const button = $('transfer-continue');
    button.textContent = leg.label;
    button.onclick = () => {
      if (leg.href) return this.openScene(leg);
      if (!this.wayfinding.player.teleport(...leg.exit.position)) {
        this.status('The lift exit is blocked. Try another route.');
        return;
      }
      this.close(true);
      this.wayfinding.directions(leg.goal);
    };
    button.focus();
  }
}
