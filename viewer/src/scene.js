// Scene data loading: index.json, manifest.json, nav.bin and the splat file.
import { NavGrid } from './nav.js';
import { walkablePin } from './pois.js';
import { sceneTransfer, doorDirectory } from './transfers.js';

/** An error with a user-facing title and message (shown on the error screen). */
export class ViewerError extends Error {
  constructor(title, message) {
    super(message);
    this.title = title;
  }
}

const SCENES = './scenes';
const ID_RE = /^[A-Za-z0-9._-]+$/;

async function fetchOk(url, what, opts) {
  let res;
  try {
    res = await fetch(url, opts);
  } catch {
    throw new ViewerError('Connection problem', `Could not download ${what}. Check your connection and reload.`);
  }
  // Some hosts (SPA fallbacks, dev servers) answer a missing file with index.html and a 200.
  if (res.ok && /text\/html/i.test(res.headers.get('content-type') ?? '')) {
    throw new ViewerError('Not found', `${what} is missing on the server (404).`);
  }
  if (!res.ok) {
    if (res.status === 404) throw new ViewerError('Not found', `${what} is missing on the server (404).`);
    throw new ViewerError('Download failed', `${what} could not be downloaded (HTTP ${res.status}).`);
  }
  return res;
}

async function fetchJson(url, what) {
  const res = await fetchOk(url, what);
  try {
    return await res.json();
  } catch {
    throw new ViewerError('Invalid scene data', `${what} is not valid JSON.`);
  }
}

/** ?scene=<id>, else the first entry of scenes/index.json. */
export async function resolveSceneId(params) {
  const wanted = params.get('scene');
  if (wanted) {
    if (!ID_RE.test(wanted)) throw new ViewerError('Scene not found', `"${wanted}" is not a valid scene id.`);
    return wanted;
  }
  const list = await fetchJson(`${SCENES}/index.json`, 'The scene list (scenes/index.json)');
  if (!Array.isArray(list) || !list[0]?.id) throw new ViewerError('No scenes', 'scenes/index.json does not list any scene.');
  return String(list[0].id);
}

/** Every scene in scenes/index.json as { id, name }; empty when the list is missing or invalid. */
export async function loadSceneList() {
  try {
    const res = await fetch(`${SCENES}/index.json`);
    const list = res.ok ? await res.json() : [];
    if (!Array.isArray(list)) return [];
    return list
      .filter((s) => s && ID_RE.test(String(s.id)))
      .map((s) => ({ id: String(s.id), name: String(s.name ?? s.id) }));
  } catch {
    return [];
  }
}

export async function loadManifest(id) {
  const base = `${SCENES}/${id}`;
  let m;
  try {
    m = await fetchJson(`${base}/manifest.json`, `Scene "${id}"`);
  } catch (e) {
    if (e instanceof ViewerError && e.title === 'Not found') {
      throw new ViewerError('Scene not found', `There is no scene called "${id}".`);
    }
    throw e;
  }
  if (typeof m.splat !== 'string') throw new ViewerError('Invalid scene data', `Scene "${id}" has no "splat" file in its manifest.`);
  const bounds = m.bounds ?? { min: [-5, 0, -5], max: [5, 3, 5] };
  const mid = [(bounds.min[0] + bounds.max[0]) / 2, bounds.min[1], (bounds.min[2] + bounds.max[2]) / 2];
  const floors = Array.isArray(m.floors) ? m.floors : [];
  // Optional: one splat per floor, each trained on that storey alone. The
  // viewer shows the walker's storey; `splat` is then not downloaded.
  const storeys = Array.isArray(m.storeySplats) && floors.length > 1 && m.storeySplats.length === floors.length &&
    m.storeySplats.every((s) => typeof s === 'string') ? m.storeySplats : null;
  return {
    id,
    base,
    gridId: typeof m.gridId === 'string' ? m.gridId : '',
    name: m.name ?? id,
    venue: typeof m.venue === 'string' ? m.venue.trim() : '',
    splat: m.splat,
    splatUrl: `${base}/${m.splat}`,
    // Optional: a smaller copy of each splat file, shown while the full one downloads.
    splats: (storeys ?? [m.splat]).map((name, i) => {
      const preview = Array.isArray(m.previewSplats) && typeof m.previewSplats[i] === 'string' ? m.previewSplats[i] : null;
      return { name, url: `${base}/${name}`, ...(preview && { preview: `${base}/${preview}` }) };
    }),
    splatQuaternion: m.splatQuaternion ?? [0, 0, 0, 1],
    splatPosition: Array.isArray(m.splatPosition) && m.splatPosition.length === 3 &&
      m.splatPosition.every(Number.isFinite) ? m.splatPosition : [0, 0, 0],
    splatScale: Number.isFinite(m.splatScale) && m.splatScale > 0 ? m.splatScale : 1,
    background: /^#[a-f0-9]{6}$/i.test(m.background) ? m.background : '#0b0d11',
    verticalFov: Number.isFinite(m.verticalFov) && m.verticalFov > 0 && m.verticalFov < 180 ? m.verticalFov : undefined,
    showWalkway: m.showWalkway !== false,
    surfaces: Array.isArray(m.surfaces) ? m.surfaces : [],
    eyeHeight: m.eyeHeight ?? 1.4,
    spawn: { position: m.spawn?.position ?? mid, yaw: m.spawn?.yaw ?? 0 },
    floors,
    navMeta: m.nav ?? null,
    bounds,
    // Optional signs in the scene, e.g. stairs that lead out of the captured floors.
    notices: Array.isArray(m.notices) ? m.notices : [],
  };
}

/** nav.bin is required: never offer walking without collision data. */
export async function loadNav(manifest) {
  const meta = manifest.navMeta;
  try {
    if (!meta) throw new Error('Missing nav metadata');
    const res = await fetchOk(`${manifest.base}/${meta.file}`, 'The walkability grid (nav.bin)');
    const buf = await res.arrayBuffer();
    return new NavGrid(meta, new Int16Array(buf));
  } catch {
    throw new ViewerError('Walking data unavailable', 'This scene needs a valid walkable map. Reload to try again.');
  }
}

// Check the neighbouring maps without decoding their splats.
export async function loadDoorways({ placed, store, nav, floors }, scenes) {
  const targets = new Map();
  const doors = placed.filter((p) => p.connection?.action &&
    sceneTransfer(p, store.sceneId) && walkablePin(nav, floors, p) &&
    scenes.some((s) => s.id === p.connection.scene));
  async function read(id) {
    const next = await loadManifest(id);
    const [grid, places] = await Promise.all([loadNav(next), fetchJson(`${next.base}/pois.json`, 'Places')]);
    return { nav: grid, floors: next.floors, splats: next.splats, surfaces: next.surfaces, places };
  }
  const links = await Promise.all(doors.map(async (door) => {
    const id = door.connection.scene;
    if (!targets.has(id)) targets.set(id, read(id));
    try {
      return doorDirectory(door, await targets.get(id));
    } catch {
      // A missing neighbour must not prevent a walk to the local entrance.
      return null;
    }
  }));
  return links.filter(Boolean);
}

/** Download a file as bytes, reporting real byte progress. total is 0 when unknown. */
export async function fetchBytes(url, what, onProgress) {
  const res = await fetchOk(url, what);
  const encoded = res.headers.get('content-encoding');
  const total = encoded ? 0 : Number(res.headers.get('content-length')) || 0;
  if (!res.body) {
    const buf = new Uint8Array(await res.arrayBuffer());
    onProgress(buf.length, buf.length);
    return buf;
  }
  const reader = res.body.getReader();
  const chunks = [];
  let loaded = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      chunks.push(value);
      loaded += value.length;
      onProgress(loaded, total);
    }
  } catch {
    throw new ViewerError('Download failed', `${what} was interrupted. Check your connection and reload.`);
  }
  const out = new Uint8Array(loaded);
  let off = 0;
  for (const c of chunks) {
    out.set(c, off);
    off += c.length;
  }
  return out;
}
