// One compressed model per deployment. Only a confirmed crossing can consume it.
const LIMIT = 100_000_000;
const SLOT = 'namma:door:v1';
let pending;

export function allowPrefetch(connection, hostname) {
  if (connection?.saveData) return false;
  // The offline viewer reads both scenes from this device, even when Wi-Fi is slow.
  if (['127.0.0.1', 'localhost', '[::1]'].includes(hostname)) return true;
  return !['slow-2g', '2g', '3g'].includes(connection?.effectiveType) &&
    (connection?.downlink == null || connection.downlink >= 2);
}

export function nextDoor({ doors, player, destination, route, minimap }, entryId) {
  if (destination) return route?.exact && doors.find((d) => d.via === destination);
  const floor = minimap.currentLevel(player.pos.y);
  let closest, range = 8;
  for (const door of doors) {
    if (door.via.floor !== floor || door.via.id === entryId) continue;
    const [x, y, z] = door.via.position;
    const d = Math.hypot(x - player.pos.x, y - player.pos.y, z - player.pos.z);
    if (d < range) { closest = door; range = d; }
  }
  return closest;
}

const slot = () => new URL('./.namma-door', location.href).href;
const version = (res) => res.headers.get('etag') || res.headers.get('last-modified');
const cacheable = (res) => res.status === 200 && version(res) &&
  !/no-store/i.test(res.headers.get('cache-control')) && !/text\/html/i.test(res.headers.get('content-type'));

async function save(record) {
  const cache = await caches.open(SLOT);
  const res = await fetch(record.url, {
    priority: 'low', mode: 'same-origin', redirect: 'error', signal: record.controller.signal,
  });
  const expected = Number(res.headers.get('content-length'));
  if (!cacheable(res) || !res.body || expected > LIMIT) {
    record.controller.abort();
    return false;
  }
  let bytes = 0;
  const stream = res.body.pipeThrough(new TransformStream({
    transform(chunk, controller) {
      bytes += chunk.byteLength;
      if (bytes > LIMIT) throw new Error('Model too large to preload');
      controller.enqueue(chunk);
    },
    flush() {
      if (!bytes || (expected && !res.headers.get('content-encoding') && bytes !== expected)) {
        throw new Error('Incomplete model');
      }
    },
  }));
  await cache.put(slot(), new Response(stream, { headers: {
    'X-Model': record.url, 'X-Version': version(res), 'X-Request': record.ticket,
  } }));
  return true;
}

export function warmDoor(door, selected) {
  if (!door?.file || (!selected && pending) || !globalThis.crypto?.randomUUID ||
      !allowPrefetch(navigator.connection, location.hostname) || !/^[\w.-]+\.(spz|ply)$/i.test(door.file.name)) return;
  const url = new URL(door.file.url, location.href).href;
  if (pending?.url === url) return;
  pending?.controller.abort();
  const record = { url, controller: new AbortController(), ticket: crypto.randomUUID() };
  const timer = setTimeout(() => record.controller.abort(), 90000);
  record.ready = save(record).catch(() => false).finally(() => clearTimeout(timer));
  pending = record;
}

export async function handOff(file) {
  const record = pending;
  if (!record || !file || record.url !== new URL(file.url, location.href).href) return;
  // Reuse an in-progress download without holding the visitor on a stalled connection.
  let timer;
  const deadline = new Promise((resolve) => {
    timer = setTimeout(() => { record.controller.abort(); resolve(false); }, 6000);
  });
  try {
    if (await Promise.race([record.ready, deadline])) {
      sessionStorage.setItem(SLOT, record.ticket);
      record.handedOff = true;
    }
  } catch { /* Private browsing may block storage. Use the normal loader. */ }
  finally { clearTimeout(timer); }
}

export function stopWarmup() {
  const record = pending;
  if (!record || record.handedOff) return;
  record.controller.abort();
  record.ready.then(async (saved) => {
    if (!saved) return;
    const cache = await caches.open(SLOT);
    const stored = await cache.match(slot());
    if (stored?.headers.get('X-Request') === record.ticket) await cache.delete(slot());
  }).catch(() => {});
}

export async function takeModel(url) {
  try {
    const ticket = sessionStorage.getItem(SLOT);
    if (!ticket) return null;
    sessionStorage.removeItem(SLOT);
    const cache = await caches.open(SLOT);
    const response = await cache.match(slot());
    if (!response || response.headers.get('X-Request') !== ticket) return null;
    await cache.delete(slot());
    if (response.headers.get('X-Model') !== new URL(url, location.href).href) return null;
    // A new export can reuse both filename and walking grid. Check the model itself.
    const current = await fetch(url, { method: 'HEAD', cache: 'no-cache', signal: AbortSignal.timeout(2500) });
    if (!cacheable(current) || version(current) !== response.headers.get('X-Version')) return null;
    return new Uint8Array(await response.arrayBuffer());
  } catch {
    return null;
  }
}
