import { CATEGORIES } from './pois.js';

const ORDINALS = ['Ground', 'First', 'Second', 'Third', 'Fourth', 'Fifth', 'Sixth', 'Seventh', 'Eighth', 'Ninth', 'Tenth'];
const LEVELS = new Map([['GF', 0], ['FF', 1], ['SF', 2], ['TF', 3]]);
export const POINT_GROUPS = [['stairs', 'Stairs'], ['lifts', 'Lift'], ['markers', 'Taped marker']];
const floorCode = (value) => typeof value === 'string' ? value.trim().toUpperCase() : '';
const positive = (value) => Number.isFinite(value) && value > 0;
const point = (value) => Array.isArray(value) && value.length === 2 && value.every(Number.isFinite);
const filled = (value) => typeof value === 'string' && Boolean(value.trim());
const samePoint = (a, b) => a[0] === b[0] && a[1] === b[1];
export const placeNameKey = (name) => name.normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '');
export const planImagePath = (value) => filled(value) && !/[:\\\u0000-\u001f]/.test(value) &&
  value.split('/').every((part) => filled(part) && !['.', '..'].includes(part));

export function floorNumber(value) {
  const code = floorCode(value);
  if (LEVELS.has(code)) return LEVELS.get(code);
  if (!/^(B\d+|\d+F)$/.test(code)) return null;
  const number = Number.parseInt(code.startsWith('B') ? code.slice(1) : code, 10);
  return Number.isSafeInteger(number) && number > 0 ? (code.startsWith('B') ? -number : number) : null;
}

export function floorName(floor) {
  if (floor.name) return floor.name;
  const number = floorNumber(floor.floor);
  if (number === null) return 'Floor';
  if (number < 0) return `Basement ${-number}`;
  return ORDINALS[number] ? `${ORDINALS[number]} floor` : `Floor ${number}`;
}

export function floorNumberFromName(value) {
  if (typeof value !== 'string') return null;
  const name = value.toLowerCase().trim();
  const ordinal = ORDINALS.findIndex((word) => word.toLowerCase() === name.replace(/ floor$/, ''));
  if (ordinal >= 0) return ordinal;
  const match = /^(floor|level|basement) (-?\d+)$/.exec(name);
  if (!match || !Number.isSafeInteger(Number(match[2]))) return null;
  return match[1] === 'basement' ? -Math.abs(Number(match[2])) : Number(match[2]);
}

export function newFloor(code, name, floors) {
  const floor = floorCode(code);
  const number = floorNumber(floor);
  if (number === null) throw new Error('Enter a survey floor code such as GF, FF, 4F or B1.');
  if (floors.some((entry) => floorNumber(entry.floor) === number)) throw new Error('That floor is already in the plan.');
  return { floor, name: name.trim(), metres_per_unit: null, walkable: [], stairs: [], lifts: [], markers: [], places: [] };
}

export function scaleFromPoints(a, b, metres) {
  if (!point(a) || !point(b) || samePoint(a, b)) throw new Error('Choose two different points on the plan.');
  if (!positive(metres)) throw new Error('Enter a distance greater than zero in metres.');
  const scale = metres / Math.hypot(b[0] - a[0], b[1] - a[1]);
  if (!positive(scale)) throw new Error('Use a shorter distance and choose two different points.');
  return scale;
}

export function validateWalkable({ kind, points, width_m }, prefix = '') {
  const corridor = kind === 'corridor';
  if (!corridor && kind !== 'area') throw new Error(`${prefix}Choose a corridor or an open area.`);
  if (!Array.isArray(points) || !points.every(point) || new Set(points.map((p) => p.join(','))).size < (corridor ? 2 : 3)) {
    throw new Error(`${prefix}${corridor ? 'A corridor needs two different points.' : 'An open area needs three different corners.'}`);
  }
  if (corridor && !positive(width_m)) throw new Error(`${prefix}Enter a corridor width greater than zero in metres.`);
  if (!corridor && !points.some(([x, y], i) => {
    const [a, b] = points[(i + 1) % points.length];
    const [c, d] = points[(i + 2) % points.length];
    return (a - x) * (d - y) !== (b - y) * (c - x);
  })) throw new Error(`${prefix}Draw the corners around an open area.`);
}

function arrayField(floor, key, message) {
  if (!Array.isArray(floor[key])) throw new Error(message);
  return floor[key];
}

function exportFloor(floor) {
  const prefix = `${floorName(floor)}. `;
  if (!positive(floor.metres_per_unit)) throw new Error(`${prefix}Set the scale using a known distance.`);
  if (floor.image !== undefined && !planImagePath(floor.image)) throw new Error(`${prefix}Choose a plan image with a valid file name.`);
  const walkable = arrayField(floor, 'walkable', `${prefix}The walkable areas are missing.`).map((shape) => {
    if (!shape) throw new Error(`${prefix}A walkable area is missing its points.`);
    validateWalkable(shape, prefix);
    const { kind, points, width_m } = shape;
    return kind === 'corridor' ? { kind, points, width_m } : { kind, points };
  });
  const features = Object.fromEntries(POINT_GROUPS.map(([key, label]) => {
    const seen = new Set();
    const items = arrayField(floor, key, `${prefix}The ${label.toLowerCase()} list is missing.`).map((entry) => {
      if (!filled(entry?.id) || !point(entry.at)) throw new Error(`${prefix}${label} needs a label and a position.`);
      const { id, at, to } = entry;
      if (seen.has(id)) throw new Error(`${prefix}Use a different label for each ${label.toLowerCase()} on this floor.`);
      seen.add(id);
      if (key !== 'stairs') return { id, at };
      if (!Array.isArray(to) || !to.length || to.some((code) => floorNumber(code) === null || floorNumber(code) === floorNumber(floor.floor))) {
        throw new Error(`${prefix}Choose which other floor the stairs lead to.`);
      }
      return { id, at, to: to.map(floorCode) };
    });
    return [key, items];
  }));
  const places = arrayField(floor, 'places', `${prefix}The places list is missing.`).map((place) => {
    if (!filled(place?.name)) throw new Error(`${prefix}Enter a name for each place.`);
    const { name, category, aliases, at, door } = place;
    if (!CATEGORIES.includes(category) || !Array.isArray(aliases) || !aliases.every(filled)) {
      throw new Error(`${prefix}Check the category and other names for ${name}.`);
    }
    if (!point(at) || (door !== undefined && !point(door))) throw new Error(`${prefix}Mark the position of ${name} on the plan.`);
    return { name, category, aliases, at, ...(door === undefined ? {} : { door }) };
  });
  const { image, metres_per_unit } = floor;
  return { floor: floorCode(floor.floor), ...(image === undefined ? {} : { image }), metres_per_unit, walkable, ...features, places };
}

function planData(floors) {
  if (!Array.isArray(floors) || !floors.length) throw new Error('Add at least one floor to the plan.');
  const seen = new Set();
  for (const floor of floors) {
    const number = floorNumber(floor?.floor);
    if (number === null) throw new Error('Each floor needs a survey floor code such as GF, FF, 4F or B1.');
    if (seen.has(number)) throw new Error('Each floor needs its own survey floor code.');
    seen.add(number);
  }
  return { version: 1, floors: floors.map(exportFloor) };
}

export function writePlan(floors) {
  const data = planData(floors);
  const empty = floors.find((floor) => !floor.walkable.length);
  if (empty) throw new Error(`${floorName(empty)}. Trace a corridor or an open area before downloading.`);
  return JSON.stringify(data, null, 2) + '\n';
}

export function readPlan(json) {
  let data;
  try {
    data = JSON.parse(json);
  } catch {
    throw new Error('This file could not be read. Choose a plan.json file.');
  }
  if (data?.version !== 1) throw new Error('Choose a floor plan saved by this editor.');
  return planData(data.floors).floors;
}

export function readPlaceDraft(json, current, width, height) {
  const badDraft = 'Choose the draft JSON made by the plan reader.';
  let data;
  try {
    data = JSON.parse(json);
  } catch {
    throw new Error(badDraft);
  }
  const source = data?.floors?.[0];
  if (data?.version !== 1 || data.floors?.length !== 1 || !source ||
      !Array.isArray(source.places) || !Array.isArray(source.missing_names) || !Array.isArray(source.unmatched_labels) ||
      !point(source.image_size)) throw new Error(badDraft);
  if (source.image !== current.image.split('/').at(-1) || !samePoint(source.image_size, [width, height]) ||
      floorNumber(source.floor) !== floorNumber(current.floor)) {
    throw new Error('Choose the draft for this floor and the image currently open.');
  }
  const onImage = (at) => point(at) && at[0] >= 0 && at[0] < width && at[1] >= 0 && at[1] < height;
  if (!source.missing_names.every(filled) || !source.unmatched_labels.every((label) => filled(label?.text) && onImage(label.at)) ||
      !source.places.every((place) => filled(place?.name) && CATEGORIES.includes(place.category) &&
        Array.isArray(place.aliases) && place.aliases.every(filled) && onImage(place.at))) throw new Error(badDraft);
  return {
    places: source.places.map(({ name, category, aliases, at }) => ({ name, category, aliases, at })),
    missing: source.missing_names,
    unmatched: source.unmatched_labels.map(({ text }) => text),
  };
}
