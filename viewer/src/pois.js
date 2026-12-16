import { nearestFloorIndex } from './nav.js';

export const CATEGORIES = ['room', 'zone', 'item', 'facility'];

export function arrivalLookAt(poi) {
  const p = poi.arrivalLookAt;
  return Array.isArray(p) && p.length === 3 && p.every(Number.isFinite) ? p : null;
}

export function labelPosition(poi) {
  const p = poi.labelPosition;
  if (!poi.position || !Array.isArray(p) || p.length !== 3 || !p.every(Number.isFinite)) return null;
  const [x, y, z] = poi.position;
  return Math.hypot(p[0] - x, p[2] - z) <= 2 && p[1] >= y && p[1] <= y + 3 ? p : null;
}

export function placePhoto(sceneId, filename) {
  if (typeof filename !== 'string' || !/^[\w-]+\.(jpe?g|png|webp)$/i.test(filename)) return null;
  if (!/^[\w.-]+$/.test(sceneId) || sceneId === '.' || sceneId === '..') return null;
  return `./scenes/${sceneId}/photos/${filename}`;
}

export function validPoi(value) {
  const p = value?.position;
  const placed = Array.isArray(p) && p.length === 3 && p.every(Number.isFinite) &&
    Number.isInteger(value.floor) && value.floor >= 0;
  return typeof value?.id === 'string' && value.id.length > 0 &&
    typeof value.name === 'string' && value.name.trim().length > 0 &&
    CATEGORIES.includes(value.category) && Array.isArray(value.aliases) &&
    value.aliases.every((alias) => typeof alias === 'string') &&
    (placed || (p === null && value.floor === null));
}

// This is also the condition used by the all-pairs route checker. A map pixel
// alone supplies neither body clearance nor the grid's exact foot height.
export function walkablePin(nav, floors, { position, floor }) {
  if (!position || !floors[floor]) return false;
  const [x, y, z] = position;
  return nearestFloorIndex(floors, y) === floor && nav.stand(x, z, y, 0, 0) === y;
}

export function mapPin(nav, floors, hit) {
  if (!hit || !floors[hit.level]) return null;
  const { x, y, z, level: floor } = hit;
  const at = nav.place(x, z, y, 0.2, 0.05);
  if (!at || nearestFloorIndex(floors, at.y) !== floor) return null;
  return { floor, position: [at.x, at.y, at.z] };
}

export const placeName = (name) => name.trim().toLowerCase().replace(/\s+/g, ' ');

// A review covers this particular door. A later refit can reuse its ID.
export function doorChecked(poi) {
  const review = poi.door_review;
  return Boolean(poi.position && review?.name === poi.name && review.floor === poi.floor &&
    review.capture_mark === poi.capture_mark && poi.position.every((v, i) => v === review.position?.[i]));
}

export function missingPlaces(roster, places) {
  const key = ({ floor, name }) => `${floor}:${placeName(name)}`;
  const placed = new Map();
  for (const p of places) {
    if (p.position) placed.set(key(p), (placed.get(key(p)) ?? 0) + 1);
  }
  return roster.filter((p) => {
    const id = key(p);
    if (!placed.get(id)) return true;
    placed.set(id, placed.get(id) - 1);
    return false;
  });
}

export class PoiStore {
  constructor(sceneId, shipped, storage = () => globalThis.localStorage, gridId = '') {
    this.sceneId = sceneId;
    this.key = `namma-space:pois:${sceneId}${gridId ? ':' + gridId : ''}`;
    this.shipped = new Map(shipped.filter(validPoi).map((p) => [p.id, p]));
    this.edits = new Map();
    this.storage = storage;
    this.persisted = true;
    try {
      const edits = JSON.parse(this.storage()?.getItem(this.key) ?? '[]');
      for (const [id, value] of edits) {
        if (typeof id === 'string' && (value === null || (validPoi(value) && value.id === id))) {
          this.edits.set(id, value);
        }
      }
    } catch {
      this.persisted = false;
    }
  }

  /** A place others can open by link: it is in the published pois.json, not only in this browser. */
  isPublished(id) {
    const original = this.shipped.get(id);
    if (!original?.position) return false;
    if (!this.edits.has(id)) return true;
    const local = this.edits.get(id);
    return local?.floor === original.floor &&
      original.position.every((value, i) => value === local.position?.[i]);
  }

  list() {
    return [...new Map([...this.shipped, ...this.edits]).values()].filter(Boolean);
  }

  save() {
    try {
      const storage = this.storage();
      storage?.setItem(this.key, JSON.stringify([...this.edits]));
      this.persisted = Boolean(storage);
    } catch {
      this.persisted = false;
    }
  }

  put(poi) {
    this.putAll([poi]);
  }

  putAll(pois) {
    if (!pois.every(validPoi)) throw new Error('Enter a name and a valid category.');
    for (const poi of pois) this.edits.set(poi.id, poi);
    this.save();
  }

  remove(id) {
    if (this.shipped.has(id)) this.edits.set(id, null);
    else this.edits.delete(id);
    this.save();
  }

  export() {
    return JSON.stringify(this.list(), null, 2) + '\n';
  }

  import(json, floors) {
    const list = JSON.parse(json);
    if (!Array.isArray(list) || !list.every(validPoi) || new Set(list.map((p) => p.id)).size !== list.length) {
      throw new Error('Choose a pois.json file with valid POIs and unique IDs.');
    }
    if (list.some((p) => ['sign', 'object', 'capture_mark'].includes(p.source))) {
      throw new Error('Review suggestions individually. Import a saved pois.json instead.');
    }
    if (floors && list.some((p) => p.position &&
        (!floors[p.floor] || nearestFloorIndex(floors, p.position[1]) !== p.floor))) {
      throw new Error('A place is on the wrong floor. Choose a pois.json for this scene.');
    }
    const edits = new Map(list.map((poi) => [poi.id, poi]));
    for (const id of this.shipped.keys()) if (!edits.has(id)) edits.set(id, null);
    this.replaceEdits(edits);
  }

  replaceEdits(edits) {
    this.edits = edits;
    this.save();
  }
}

function normalize(value) {
  return value.normalize('NFKD').replace(/\p{M}/gu, '').toLowerCase()
    .replace(/(\p{L})(\p{N})/gu, '$1 $2').replace(/[\s-]+/g, ' ').trim();
}

// Optimal string alignment (adjacent transpositions count as one edit).
function editDistance(a, b) {
  let older, prev = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    const row = [i];
    for (let j = 1; j <= b.length; j++) {
      row[j] = Math.min(prev[j] + 1, row[j - 1] + 1, prev[j - 1] + (a[i - 1] !== b[j - 1]));
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) {
        row[j] = Math.min(row[j], older[j - 2] + 1);
      }
    }
    older = prev;
    prev = row;
  }
  return prev[b.length];
}

const words = (s) => s.match(/[\p{L}\p{N}]+/gu) ?? [];

function wordScore(query, word) {
  if (word === query) return 0;
  if (word.startsWith(query)) return 1;
  if (word.includes(query)) return 2;
  // A one-digit difference can be the door opposite, even when the spelling is nearly identical.
  if (/\p{N}/u.test(query)) return Infinity;
  const tolerance = query.length >= 6 ? 2 : query.length >= 3 ? 1 : 0;
  if (!tolerance || Math.abs(word.length - query.length) > tolerance) return Infinity;
  const distance = editDistance(query, word);
  return distance <= tolerance ? 2 + distance : Infinity;
}

export function searchPois(list, query, floors, from) {
  const q = normalize(query);
  const joined = q.replaceAll(' ', '');
  const tokens = words(q);
  const matches = [];
  for (const poi of list) {
    if (!poi.position) continue;
    const floor = floors[poi.floor]?.name ?? `Floor ${poi.floor + 1}`;
    const fields = [poi.name, ...poi.aliases, poi.category, floor].map(normalize);
    let score = Infinity;
    if (!q) score = 0;
    else if (fields[0] === q || fields[0].replaceAll(' ', '') === joined) score = 0;
    else if (fields.includes(q)) score = 1;
    else if (fields.some((f) => f.startsWith(q))) score = 2;
    else if (fields.some((f) => f.includes(q) || f.replaceAll(' ', '').includes(joined))) score = 3;
    else if (tokens.length) {
      const candidates = fields.flatMap(words);
      score = 4 + tokens.reduce((sum, token) => sum + Math.min(...candidates.map((w) => wordScore(token, w))), 0);
    }
    if (!Number.isFinite(score)) continue;
    const [x, y, z] = poi.position;
    matches.push({ poi, floor, score, distance: Math.hypot(x - from.x, y - from.y, z - from.z) });
  }
  return matches.sort((a, b) => a.score - b.score || a.distance - b.distance || a.poi.name.localeCompare(b.poi.name));
}
