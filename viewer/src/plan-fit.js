import { floorNumber, floorNumberFromName, planImagePath } from './plan.js';

export function readPlanFit(data, floors) {
  const entries = Array.isArray(data?.floors) ? data.floors : [];
  const fit = new Map();
  const normalize = (name) => typeof name === 'string' ? name.trim().toLowerCase() : '';
  const levels = floors.map(({ code, name }) => floorNumber(code) ?? floorNumber(name) ?? floorNumberFromName(name));
  const ordered = [...new Set(entries.map((row) => floorNumber(row?.floor)))].sort((a, b) => a - b);
  const canMatchByOrder = !ordered.includes(null) && entries.length === floors.length && ordered.length === floors.length;
  for (const entry of entries) {
    const code = normalize(entry?.floor);
    if (!code || entry.method === 'failed') continue;
    const number = floorNumber(code);
    const explicit = Number.isInteger(entry.floor_index);
    let index = explicit ? entry.floor_index : floors.findIndex((floor) =>
      normalize(floor.name) === code);
    if (!explicit && index < 0 && number !== null) {
      index = levels.indexOf(number);
      if (index < 0 && canMatchByOrder && levels[ordered.indexOf(number)] === null) index = ordered.indexOf(number);
    }
    if (!floors[index] || fit.has(index)) continue;
    if (number !== null && floorNumber(floors[index].code) !== null && floorNumber(floors[index].code) !== number) continue;
    const { transform, image, ambiguous, places } = entry;
    const { scale, theta, tx, tz } = transform ?? {};
    const valid = [scale, theta, tx, tz].every(Number.isFinite) && scale > 0;
    fit.set(index, {
      overlay: valid && planImagePath(image) ? { image, scale, theta, tx, tz } : null,
      checks: Array.isArray(places) ? places.filter((place) =>
        typeof place?.id === 'string' && place.id && (ambiguous === true || place.flagged === true)).map((place) => place.id) : [],
    });
  }
  return fit;
}

export async function loadPlanFit(manifest) {
  try {
    const response = await fetch(`${manifest.base}/plan_fit.json`);
    if (response.ok) return readPlanFit(await response.json(), manifest.floors);
  } catch {
    // Plans are optional. Navigation can still use the walkable map and places.
  }
  return new Map();
}

export async function loadPlanImage(base, { image, scale, theta, tx, tz }) {
  const picture = new Image();
  picture.src = `${base}/${image.split('/').map(encodeURIComponent).join('/')}`;
  try {
    await picture.decode();
  } catch {
    return null;
  }
  const a = scale * Math.cos(theta), b = scale * Math.sin(theta);
  const w = picture.naturalWidth, h = picture.naturalHeight;
  const corners = [[0, 0], [w, 0], [w, h], [0, h]].map(([x, y]) => [a * x - b * y + tx, b * x + a * y + tz]);
  return corners.flat().every(Number.isFinite) ? { picture, a, b, tx, tz, corners } : null;
}
