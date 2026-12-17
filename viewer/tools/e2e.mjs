// End-to-end check in real Chrome (Playwright). Needs the dev or preview server running.
//   node tools/e2e.mjs [baseUrl] [--headless] [--shots=<dir>]
// Uses the test-house fixture (node tools/make_test_scene.mjs).
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { json } from 'node:stream/consumers';
import { chromium } from 'playwright';

const base = (process.argv.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:5391/').replace(/\/?$/, '/');
const shotsDir = process.argv.find((a) => a.startsWith('--shots='))?.slice(8);
if (shotsDir) mkdirSync(shotsDir, { recursive: true });
const shot = (page, name) => shotsDir && page.screenshot({ path: join(shotsDir, `${name}.png`) });

let failed = 0, passed = 0;
const check = (ok, name, detail = '') => {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? `  (${detail})` : ''}`);
  if (!ok) failed++;
  else passed++;
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const BENIGN = /X4122|X3203|X3550|\[vite\]|Program Info Log|GPU stall due to ReadPixels/;

const browser = await chromium.launch({
  channel: 'chrome', headless: process.argv.includes('--headless'), args: ['--ignore-gpu-blocklist', '--mute-audio'],
});

async function open(url, { viewport = { width: 1280, height: 720 }, ...ctxOpts } = {}) {
  const context = await browser.newContext({ viewport, ...ctxOpts });
  const page = await context.newPage();
  const errors = [];
  page.on('console', (m) => m.type() === 'error' && !BENIGN.test(m.text()) && errors.push(m.text()));
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  await page.goto(url);
  return { context, page, errors };
}
const V = (page, fn, arg) => page.evaluate(fn, arg);
const aimAtEntrance = (page) => V(page, () => {
  const { player, camera, wayfinding } = __viewer;
  const [x, y, z] = wayfinding.pins.find((p) => p.poi.id === 'entrance').anchor;
  const dx = x - player.pos.x, dy = y + 1.7 - camera.position.y, dz = z - player.pos.z;
  __viewer.setLook(Math.atan2(-dx, -dz), Math.atan2(dy, Math.hypot(dx, dz)));
});
let recovered = 0;
/** Chrome drops pointer lock when the window loses OS focus (the viewer then pauses, correctly). Recover and count it. */
async function ensurePlaying(page) {
  await page.bringToFront();
  if ((await V(page, () => __viewer.state)) === 'playing') return;
  recovered++;
  console.log('  (window lost focus / lock: viewer was paused, pressing Resume)');
  const st = await V(page, () => __viewer.state);
  if (st === 'paused') await page.click('#resume');
  else if (st === 'map') await page.keyboard.press('KeyM');
  await sleep(1500);
}
// A point where the 3D view itself takes the click, not a place label drawn over it.
const openView = (page) => V(page, () => [[640, 360], [640, 600], [200, 600], [1080, 600], [200, 200], [1080, 300]]
  .find(([x, y]) => document.elementFromPoint(x, y)?.id === 'view'));
const pos = (page) => V(page, () => ({ ...__viewer.player.pos, eyeY: __viewer.player.eyeY, yaw: __viewer.player.yaw }));

/** Walk toward a world point holding W, steering by setting the yaw; resolves when within tol. */
async function walkTo(page, x, z, { tol = 0.12, ms = 20000, fast = true } = {}) {
  await ensurePlaying(page);
  await page.keyboard.down('KeyW');
  if (fast) await page.keyboard.down('ShiftLeft');
  const t0 = Date.now();
  let p;
  while (Date.now() - t0 < ms) {
    p = await pos(page);
    const dx = x - p.x;
    const dz = z - p.z;
    if (Math.hypot(dx, dz) < tol) break;
    // forward = (-sin yaw, -cos yaw)  =>  yaw = atan2(-dx, -dz)
    await V(page, (yaw) => __viewer.setLook(yaw, 0), Math.atan2(-dx, -dz));
    await sleep(30);
  }
  await page.keyboard.up('KeyW');
  if (fast) await page.keyboard.up('ShiftLeft');
  await sleep(400);
  return pos(page);
}

/* ------------------------------------------------------------ phase 1: real pointer lock */
{
  const { context, page: lp, errors: le } = await open(`${base}?scene=test-house&debug=1`);
  await lp.waitForSelector('#start:not([disabled])', { timeout: 60000 });
  await lp.click('#start');
  await sleep(800);
  const locked = await V(lp, () => Boolean(document.pointerLockElement));
  check(locked, 'Start acquires pointer lock');
  check(await lp.isHidden('#open-editor'), 'visitors do not see the place editor');
  if (locked) {
    await lp.keyboard.press('/');
    await lp.waitForSelector('#place-query:focus');
    await lp.waitForFunction(() => !document.pointerLockElement);
    check(await lp.isVisible('#place-search'), 'search opens from pointer-locked walk');
    await lp.fill('#place-query', 'entry');
    await lp.click('#place-close');
    await lp.waitForFunction(() => Boolean(document.pointerLockElement));
    check(await lp.isHidden('#place-dialog'), 'closing search restores pointer lock');
    // Aim at the entrance label, which sits on the nearest wall at door-sign height.
    await aimAtEntrance(lp);
    await lp.waitForFunction(() => __viewer.wayfinding.aimed?.id === 'entrance');
    await V(lp, () => {
      for (const [id, text] of [['entrance', 'Main door, facing the stairs.'], ['reading-room', 'Quiet room past the stairs.']]) {
        __viewer.wayfinding.placed.find((p) => p.id === id).description = text;
      }
    });
    await lp.keyboard.press('KeyE');
    check(await lp.textContent('#place-title') === 'Entrance' && await lp.isVisible('#place-info'),
      'E opens the aimed pin while pointer locked');
    check(await lp.textContent('#place-desc') === 'Main door, facing the stairs.' && await lp.isVisible('#place-desc'),
      'the place card shows its description');
    await lp.click('#place-close');
    await lp.waitForFunction(() => Boolean(document.pointerLockElement));
    // Moving the locked mouse to a coordinate first turns the player away from the pin.
    await lp.mouse.down();
    await lp.mouse.up();
    await lp.waitForSelector('#place-info:not([hidden])');
    check(await lp.textContent('#place-title') === 'Entrance', 'clicking the aimed pin opens the same details as E');
    await lp.click('#place-close');
    await lp.waitForFunction(() => Boolean(document.pointerLockElement));
    await lp.keyboard.press('/');
    await lp.fill('#place-query', 'reading room');
    check(await lp.textContent('#place-result-0 .description') === 'Quiet room past the stairs.',
      'search results show a description under the name');
    await lp.keyboard.press('Enter');
    await lp.waitForFunction(() => Boolean(document.pointerLockElement && __viewer.wayfinding.route));
    // a programmatic unlock stands in for Esc (Chrome swallows the Esc keydown while locked)
    await V(lp, () => document.exitPointerLock());
    await sleep(400);
    check((await V(lp, () => __viewer.state)) === 'paused' && (await lp.isVisible('#pause')), 'losing pointer lock shows the pause overlay');
    check(await lp.isHidden('#route-panel') && await V(lp, () => Boolean(__viewer.wayfinding.route)), 'pause hides the route panel and preserves directions');
    check(await lp.isHidden('#ar-phone'), 'the phone AR offer stays hidden on a local address a phone cannot open');
    await V(lp, () => { document.getElementById('ar-phone').hidden = false; });
    await lp.click('#ar-phone');
    await lp.waitForSelector('#ar-qr:not([hidden])');
    check(/^data:image\/svg/.test(await lp.getAttribute('#ar-qr img', 'src')), 'the phone AR offer shows a QR code of this scene');
    await lp.click('#ar-phone');
    await V(lp, () => { document.getElementById('ar-phone').hidden = true; });
    await lp.keyboard.press('Escape');
    await lp.waitForFunction(() => __viewer.state === 'playing' && (document.pointerLockElement || __viewer.input.dragLook));
    check(await lp.isHidden('#pause'), 'Escape resumes from the pause menu');
    // An Escape key may resume in drag-look mode until a click grants mouse capture.
    if (await V(lp, () => Boolean(document.pointerLockElement))) {
      await V(lp, () => document.exitPointerLock());
    } else {
      await lp.keyboard.press('Escape');
    }
    await lp.waitForFunction(() => __viewer.state === 'paused');
    await lp.click('#resume');
    await sleep(900);
    check((await V(lp, () => __viewer.state)) === 'playing' && (await V(lp, () => Boolean(document.pointerLockElement))), 'Resume re-acquires pointer lock');
    await V(lp, () => {
      document.hasFocus = () => false;
      window.dispatchEvent(new Event('blur'));
      document.exitPointerLock();
    });
    await sleep(400);
    check(await V(lp, () => __viewer.state === 'playing' && !document.pointerLockElement && __viewer.input.dragLook) &&
      await lp.isHidden('#pause'), 'losing the mouse to another window keeps playing, without the menu');
    await V(lp, () => delete document.hasFocus);
    await sleep(800); // Chrome refuses a new capture right after an unlock
    await lp.mouse.click(...await openView(lp));
    await lp.waitForFunction(() => Boolean(document.pointerLockElement));
    await lp.mouse.click(640, 360, { button: 'right' });
    await sleep(300);
    check(await V(lp, () => __viewer.state === 'playing' && !document.pointerLockElement && __viewer.input.dragLook) &&
      await lp.isHidden('#pause'), 'right click releases the mouse without opening the menu');
    check(await V(lp, () => !__viewer.renderer.domElement.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true }))),
      'the 3D view suppresses the browser context menu');
    const released = await pos(lp);
    await lp.keyboard.down('KeyS');
    await sleep(500);
    await lp.keyboard.up('KeyS');
    const walked = await pos(lp);
    check(Math.hypot(walked.x - released.x, walked.z - released.z) > 0.1, 'walking still works after a right-click release');
    await lp.keyboard.down('KeyW');
    const dropped = await V(lp, () => {
      document.body.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true }));
      return __viewer.input.keys.size === 0;
    });
    await lp.keyboard.up('KeyW');
    check(dropped, 'a context menu outside the view drops held keys, so the walker cannot run on alone');
    await lp.mouse.click(...await openView(lp));
    await lp.waitForFunction(() => Boolean(document.pointerLockElement));
    check(await V(lp, () => __viewer.state === 'playing'), 'left click on the view captures the mouse again');
    const tint = () => V(lp, () => ({ on: __viewer.wayfinding.floorTint.mesh.visible, level: __viewer.wayfinding.floorTint.level }));
    await sleep(800);
    const still = await tint();
    await lp.keyboard.down('KeyW');
    await sleep(450);
    const walking = await tint();
    await lp.keyboard.up('KeyW');
    await sleep(900);
    const stopped = await tint();
    check(!still.on && walking.on && walking.level === 1 && !stopped.on,
      'the walkable floor tint shows while walking and fades out after stopping');
    await lp.keyboard.down('KeyB');
    await sleep(450);
    const held = await tint();
    await lp.keyboard.up('KeyB');
    await lp.keyboard.press('KeyV');
    await sleep(450);
    const always = await tint();
    await lp.keyboard.press('KeyV');
    await lp.keyboard.down('KeyW');
    await sleep(300);
    const off = await tint();
    await lp.keyboard.up('KeyW');
    await lp.keyboard.press('KeyV');
    check(held.on && always.on && !off.on &&
      await lp.getAttribute('#floor-pick [data-mode="moving"]', 'aria-checked') === 'true',
    'B shows the walkable floor while held; V cycles it through always, off and back to while moving');
    await lp.keyboard.press('KeyX');
    check(await lp.isHidden('#route-panel'), 'X clears directions while the mouse is locked');

    await V(lp, () => {
      __viewer.renderer.domElement.requestPointerLock = async () => {
        throw new DOMException('Mouse capture denied', 'NotAllowedError');
      };
      document.exitPointerLock();
    });
    await lp.waitForFunction(() => __viewer.state === 'paused');
    await lp.click('#resume');
    check(await V(lp, () => __viewer.state === 'playing' && __viewer.input.dragLook &&
      document.activeElement === __viewer.renderer.domElement), 'denied mouse recapture keeps the scene and keyboard focused');
    const before = await pos(lp);
    await lp.keyboard.down('KeyW');
    await sleep(450);
    await lp.keyboard.up('KeyW');
    const after = await pos(lp);
    check(Math.hypot(after.x - before.x, after.z - before.z) > 0.1, 'WASD moves the player when mouse recapture is denied');
    // A tap whose key goes down and up before the next frame still takes a short step.
    for (const code of ['KeyS', 'KeyW']) {
      await sleep(500);
      const b = await pos(lp);
      await V(lp, (c) => {
        window.dispatchEvent(new KeyboardEvent('keydown', { code: c }));
        window.dispatchEvent(new KeyboardEvent('keyup', { code: c }));
      }, code);
      await sleep(600);
      const a = await pos(lp);
      const step = Math.hypot(a.x - b.x, a.z - b.z);
      check(step > 0.06 && step < 0.3, `a same-frame ${code} tap takes a short step`, `${(step * 100).toFixed(1)} cm`);
    }
  }
  check(le.length === 0, 'no console errors in the pointer-lock phase', le.slice(0, 2).join(' | '));
  await context.close();
}

/* ------------------------------------------------------------ phase 2: main scenario (lock=0: physical mouse noise cannot turn the camera) */
const { page, errors } = await open(`${base}?scene=test-house&debug=1&lock=0&edit=1`); // edit=1: the place editor is checked below
await page.waitForSelector('#start:not([disabled])', { timeout: 60000 });
check(await page.isVisible('#loading'), 'start overlay visible');
check((await page.textContent('#scene-name')) === 'Test house', 'scene name shown', await page.textContent('#scene-name'));
check((await page.textContent('#start')) === 'Start', 'start button is ready');
check((await page.textContent('#bar-text')) === 'Ready to explore', 'progress finished', await page.textContent('#bar-text'));
await shot(page, '01-loading');

const gpu = await V(page, () => __viewer.gpu);
console.log('GPU:', gpu);

await page.click('#start');
await sleep(800);
const locked = false; // this phase runs in drag-look mode
check((await V(page, () => __viewer.state)) === 'playing', 'state is playing after click');
check(await page.isVisible('#hud'), 'HUD visible');
await shot(page, '02-spawn');

// Search, route, click a pin on the full map, then jump to a result.
{
  await page.keyboard.press('/');
  await page.waitForSelector('#place-query:focus');
  const largerRoster = await V(page, () => {
    const way = __viewer.wayfinding;
    const old = way.placed;
    const query = document.getElementById('place-query');
    const list = document.getElementById('place-results');
    const search = (q) => { query.value = q; query.dispatchEvent(new Event('input')); };
    try {
      way.placed = Array.from({ length: 105 }, (_, i) => ({ ...old[0], id: String(i), name: 'Office ' + (100 + i) }));
      search('office');
      const first = list.childElementCount;
      for (let i = 0; i < 42; i++) query.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown' }));
      const selected = list.querySelector('[aria-selected=true]')?.id;
      search('Office205');
      return first < 105 && selected === 'place-result-42' && list.childElementCount === 0;
    } finally {
      way.placed = old;
      search('');
    }
  });
  check(largerRoster, 'arrow keys reach later results and non-existent room numbers have no match');
  const start = await pos(page);
  await page.keyboard.type('librray');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('ArrowUp');
  const after = await pos(page);
  const text = await page.textContent('#place-results');
  check(text.includes('Reading Room') && text.includes('First floor'), 'search finds a typo in a POI alias and labels its floor');
  check(start.x === after.x && start.z === after.z, 'typing and arrow keys in search leave the player still');
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => Boolean(__viewer.wayfinding.route?.exact));
  check(await page.isVisible('#route-panel') && (await page.textContent('#route-cue')).includes('stairs up to First floor'),
    'Enter starts walking directions with a floor-change cue');
  check(await V(page, () => __viewer.wayfinding.routeGroup.children.some((m) => m.visible && m.geometry.attributes.position.count > 0) &&
    __viewer.minimap.routes.every(Boolean)), 'directions produce a 3D ribbon and route paths on both floor maps');
  await page.keyboard.press('KeyM');
  await page.waitForSelector('#map:not([hidden])');
  const pin = await V(page, () => {
    const canvas = document.getElementById('map-canvas');
    const v = __viewer.minimap.bigView;
    const rect = canvas.getBoundingClientRect();
    return { x: rect.left + (v.a * 2.5 + v.c * 0.95 + v.e) * rect.width / canvas.width,
      y: rect.top + (v.b * 2.5 + v.d * 0.95 + v.f) * rect.height / canvas.height };
  });
  await page.mouse.click(pin.x, pin.y);
  check(await page.textContent('#place-title') === 'Entrance' && await page.isVisible('#place-info'),
    'a full-map pin opens its details');
  await page.click('#place-close');
  const label = await V(page, () => {
    const r = document.getElementById('map-canvas').getBoundingClientRect();
    const hit = __viewer.minimap.pinLabels[0];
    return { x: r.left + hit.x, y: r.top + hit.y, name: hit.poi.name };
  });
  await page.mouse.click(label.x, label.y);
  check(await page.isVisible('#place-info') && await page.textContent('#place-title') === label.name,
    'selecting a map label opens the right door instead of setting a waypoint');
  await page.click('#place-close');
  await page.click('#map-close');
  const previousRoute = await V(page, () => __viewer.wayfinding.requestId);
  await V(page, () => __viewer.player.teleport(9, 0, 1.1));
  await page.waitForFunction((id) => __viewer.wayfinding.requestId > id && __viewer.wayfinding.route?.points[0][0] === 9, previousRoute);
  check((await page.textContent('#route-cue')).includes('First floor'), 'moving away from the route recomputes directions');
  await page.click('#route-clear');
  check(await page.isHidden('#route-panel'), 'Clear removes the route panel');
  {
    // Guide me: hands-free from here up the stairs to the reading room, then back to where the run was.
    const home = await pos(page);
    await V(page, () => __viewer.wayfinding.directions(__viewer.wayfinding.placed.find((p) => p.id === 'reading-room')));
    await page.waitForFunction(() => Boolean(__viewer.wayfinding.route?.exact));
    await page.click('#route-guide');
    const t0 = Date.now();
    await page.waitForFunction(() => !__viewer.wayfinding.destination, null, { timeout: 60000 }).catch(() => {});
    const end = await pos(page);
    check(end.y > 2.5 && await page.isHidden('#route-panel') && (await page.textContent('#route-guide')) === 'Guide me',
      'Guide me walks up the stairs to the destination and hands back control', `${((Date.now() - t0) / 1000).toFixed(1)} s, y ${end.y.toFixed(2)}`);
    await V(page, () => __viewer.wayfinding.directions(__viewer.wayfinding.placed.find((p) => p.id === 'entrance')));
    await page.waitForFunction(() => Boolean(__viewer.wayfinding.route));
    await page.click('#route-guide');
    await sleep(1500);
    const moving = await pos(page);
    await page.keyboard.down('KeyS');
    await sleep(200);
    await page.keyboard.up('KeyS');
    check((await page.textContent('#route-guide')) === 'Guide me' && Math.hypot(moving.x - end.x, moving.z - end.z) > 0.3,
      'pressing a movement key takes over from the guide');
    await page.click('#route-clear');
    await V(page, ({ x, y, z, yaw }) => {
      __viewer.player.teleport(x, y, z);
      __viewer.setLook(yaw, 0);
      document.getElementById('toast').textContent = ''; // the guided arrival's note must not satisfy a later wait
    }, home);
  }
  await page.click('#open-search');
  await page.fill('#place-query', 'reading room');
  await page.click('#search-jump');
  check(Math.abs((await pos(page)).y - 3.05) < 0.02, 'Go there teleports to the correct floor');
  await V(page, () => (__viewer.player.teleport(2.5, 0, 2.0), __viewer.setLook(0, 0)));
  await page.getByRole('button', { name: 'Entrance', exact: true }).click();
  check(await page.isVisible('#place-info') && (await page.textContent('#place-title')) === 'Entrance', 'clicking a 3D pin opens its details');
  await page.click('#place-close');
  await page.keyboard.press('/');
  await page.fill('#place-query', 'Entrance');
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => Boolean(__viewer.wayfinding.route));
  await V(page, () => __viewer.player.teleport(2.5, 0, 1.1));
  await page.waitForFunction(() => document.getElementById('toast').textContent === 'You have arrived');
  check(await page.isHidden('#route-panel'), 'arriving within 1 m clears the route and shows an arrival note');
  await V(page, async () => {
    __viewer.player.teleport(5.2, 0, 3.575);
    await __viewer.wayfinding.directions({ name: 'Across the wall', position: [5.2, 0, 4.525], floor: 0 });
  });
  check(await page.isVisible('#route-panel'), 'a destination across a wall remains active within 1 m');
  await page.click('#route-clear');
  await V(page, () => (__viewer.player.teleport(2.5, 0, 2.0), __viewer.setLook(0, -0.7)));
  await page.waitForFunction(() => __viewer.camera.rotation.x < -0.65);

  await page.keyboard.press('KeyT');
  await page.click('#poi-paste summary');
  await page.fill('#poi-names', 'Field desk\nTicket counter');
  await page.click('#poi-add-names');
  check((await page.textContent('#poi-select')).includes('Field desk (Unplaced)'), 'pasting names creates unplaced POIs');
  await page.click('#poi-move');
  await page.click('#poi-form [type=submit]');
  check((await page.textContent('#poi-select')).includes('Field desk (Ground floor)'), 'an unplaced POI can be placed and saved');
  await page.click('#poi-delete');
  await page.click('#poi-new');
  await page.fill('#poi-name', 'Marked on floor');
  await page.click('#poi-aim-move');
  await page.click('#poi-form [type=submit]');
  check(await V(page, () => {
    const poi = __viewer.wayfinding.placed.find((p) => p.name === 'Marked on floor');
    return poi?.floor === 0 && poi.position[2] < __viewer.player.pos.z;
  }), 'placing at the crosshair captures a walkable floor point');
  await page.click('#poi-delete');
  const exported = page.waitForEvent('download');
  await page.click('#poi-export');
  const download = await exported;
  const places = await json(await download.createReadStream());
  check(download.suggestedFilename() === 'pois.json' && places.some((p) => p.name === 'Ticket counter' && !p.position),
    'export downloads the edited places and unplaced names');
  await page.locator('#poi-file').setInputFiles({
    name: 'pois.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(places)),
  });
  await page.waitForFunction(() => document.getElementById('place-status').textContent === 'Imported places.');
  check((await page.textContent('#poi-select')).includes('Ticket counter (Unplaced)'), 'import restores the exported list');
  await page.click('#place-close');
}

// --- movement smoothing: no instant start/stop
await ensurePlaying(page);
{
  await V(page, () => __viewer.setLook(Math.PI / 2, 0)); // face west along the room
  const a = await pos(page);
  await page.keyboard.down('KeyW');
  await sleep(40);
  const v1 = await V(page, () => Math.hypot(__viewer.player.vel.x, __viewer.player.vel.z));
  await sleep(900);
  const v2 = await V(page, () => Math.hypot(__viewer.player.vel.x, __viewer.player.vel.z));
  await page.keyboard.up('KeyW');
  await sleep(30);
  const v3 = await V(page, () => Math.hypot(__viewer.player.vel.x, __viewer.player.vel.z));
  check(v1 < 1.0 && v2 > 1.2 && v2 <= 1.31, 'walk speed ramps to ~1.3 m/s', `v@40ms=${v1.toFixed(2)} v@1s=${v2.toFixed(2)}`);
  check(v3 > 0.1 && v3 < v2, 'deceleration is smoothed, not instant', `v@30ms after release=${v3.toFixed(2)}`);
  await sleep(600);
  const b = await pos(page);
  check(b.x < a.x, 'moved west with yaw=pi/2', `x ${a.x.toFixed(2)} -> ${b.x.toFixed(2)}`);
}

// --- walls
await ensurePlaying(page);
await V(page, () => (__viewer.player.teleport(2.5, 0, 2.0), __viewer.setLook(0, 0)));
await sleep(200);
{
  await page.keyboard.down('KeyW');
  await page.keyboard.down('ShiftLeft');
  await sleep(2500);
  await page.keyboard.up('KeyW');
  await page.keyboard.up('ShiftLeft');
  const p = await pos(page);
  const clearance = await V(page, () => 0.3 + __viewer.nav.radius);
  check(p.z >= clearance - 1e-6 && p.z <= clearance + 0.1, 'walking into the north wall stops at a body radius', `z=${p.z.toFixed(3)} (wall at 0.30)`);
  await shot(page, '03-at-wall');
}
await ensurePlaying(page);
// sliding: face north-west into the north wall; x must keep decreasing while z is pinned
{
  await V(page, () => __viewer.setLook(Math.PI / 4, 0));
  const a = await pos(page);
  await page.keyboard.down('KeyW');
  await sleep(1000);
  await page.keyboard.up('KeyW');
  const b = await pos(page);
  check(b.x < a.x - 0.5 && Math.abs(b.z - a.z) < 0.02, 'slides along the wall', `dx=${(b.x - a.x).toFixed(2)} dz=${(b.z - a.z).toFixed(3)}`);
}
// pillar in room B is solid
await ensurePlaying(page);
{
  await V(page, () => __viewer.player.teleport(9.1, 0, 0.8));
  await V(page, () => __viewer.setLook(0, 0)); // toward -Z? pillar is at z 1.8..2.2 so face +Z
  await V(page, () => __viewer.setLook(Math.PI, 0));
  await page.keyboard.down('KeyW');
  const trace = [];
  for (let i = 0; i < 6; i++) {
    await sleep(300);
    const q = await pos(page);
    trace.push(`${q.x.toFixed(2)},${q.z.toFixed(2)}`);
  }
  await page.keyboard.up('KeyW');
  const p = await pos(page);
  console.log('pillar trace (x,z):', trace.join('  '));
  check(p.z < 1.8, 'pillar blocks the player', `z=${p.z.toFixed(2)} (pillar starts z=1.8)`);
}

// --- route to the first floor with a sampled eye height, stairs included
await V(page, () => (__viewer.player.teleport(2.5, 0, 2.0), __viewer.setLook(0, 0)));
await sleep(300);
const eyeSamples = [];
const sampler = setInterval(async () => {
  try {
    eyeSamples.push(await V(page, () => [performance.now(), __viewer.player.eyeY]));
  } catch {
    /* page closing */
  }
}, 16);
const labelBefore = await page.textContent('#mini-label');
let p = null;
for (const [x, z] of [[2.5, 3.5], [2.5, 4.9], [11.9, 4.9], [11.9, 6.3], [7.2, 6.3], [5.0, 6.3]]) {
  p = await walkTo(page, x, z, { fast: false });
  if (x === 11.9 && z === 6.3) await shot(page, '04-stair-foot');
  if (x === 7.2) await shot(page, '05-stair-top');
}
clearInterval(sampler);
check(labelBefore === 'Ground floor', 'minimap label starts on Ground floor', labelBefore);
check(Math.abs(p.y - 3.05) < 0.02, 'climbed the stairs to the first floor', `foot y=${p.y.toFixed(3)}`);
const labelAfter = await page.textContent('#mini-label');
check(labelAfter === 'First floor', 'floor label switches to First floor', labelAfter);
// eye smoothness: per-sample jump must stay small even though foot height is quantised by nav cells
let maxJump = 0;
for (let i = 1; i < eyeSamples.length; i++) maxJump = Math.max(maxJump, Math.abs(eyeSamples[i][1] - eyeSamples[i - 1][1]));
check(maxJump < 0.06, 'eye height is smooth over the stairs', `max step between samples ${maxJump.toFixed(3)} m over ${eyeSamples.length} samples`);
await shot(page, '06-first-floor');

// --- minimap updates as we move
{
  const hash = () => V(page, () => {
    const c = document.getElementById('mini-canvas');
    return Array.from(c.getContext('2d').getImageData(0, 0, c.width, c.height).data.filter((_, i) => i % 97 === 0)).join(',');
  });
  const h1 = await hash();
  await V(page, () => __viewer.setLook(Math.PI / 2, 0));
  await page.keyboard.down('KeyW');
  await sleep(1200);
  await page.keyboard.up('KeyW');
  const h2 = await hash();
  check(h1 !== h2, 'minimap redraws as the player moves');
}

// --- big map + waypoint
await page.keyboard.press('KeyM');
await sleep(300);
check((await V(page, () => __viewer.state)) === 'map', 'M opens the big map');
check(await page.isVisible('#map-canvas'), 'big map visible');
const tabs = await page.$$eval('#map-tabs button', (b) => b.map((x) => x.textContent));
check(tabs.join('|') === 'Ground floor|First floor', 'map has a tab per floor', tabs.join('|'));
await shot(page, '07-map-first');
await page.click('#map-tabs button:first-child');
await sleep(150);
await shot(page, '08-map-ground');
// click the centre of room A on the ground-floor level: world (3, 2)
const pt = await V(page, () => {
  const m = __viewer.minimap;
  const v = m.bigView;
  const r = document.getElementById('map-canvas').getBoundingClientRect();
  const k = r.width / document.getElementById('map-canvas').width;
  return { x: r.left + (v.a * 3 + v.c * 2 + v.e) * k, y: r.top + (v.b * 3 + v.d * 2 + v.f) * k };
});
const beforeWaypoint = await pos(page);
await page.mouse.click(pt.x, pt.y);
await page.waitForFunction(() => __viewer.wayfinding.destination?.name === 'Map waypoint' && __viewer.wayfinding.route);
{
  const q = await pos(page);
  const end = await V(page, () => __viewer.minimap.routeEnd);
  check((await V(page, () => __viewer.state)) === 'map', 'setting a waypoint leaves the map open');
  check(Math.hypot(q.x - beforeWaypoint.x, q.y - beforeWaypoint.y, q.z - beforeWaypoint.z) < 0.02, 'waypoint does not teleport the player');
  check(end && Math.abs(end[0] - 3) < 0.4 && Math.abs(end[2] - 2) < 0.4 && Math.abs(end[1]) < 0.01, 'map marks the route endpoint on the clicked floor');
}
await page.click('#map-close');
check(await page.isVisible('#route-panel'), 'closing the map leaves directions active');
await page.click('#route-clear');
await V(page, () => __viewer.player.teleport(2.5, 0, 2));
// set an upstairs waypoint by selecting the other floor tab
await page.keyboard.press('KeyM');
await sleep(200);
await page.click('#map-tabs button:nth-child(2)');
await sleep(150);
const pt2 = await V(page, () => {
  const v = __viewer.minimap.bigView;
  const r = document.getElementById('map-canvas').getBoundingClientRect();
  const k = r.width / document.getElementById('map-canvas').width;
  return { x: r.left + (v.a * 3 + v.c * 2 + v.e) * k, y: r.top + (v.b * 3 + v.d * 2 + v.f) * k };
});
await page.mouse.click(pt2.x, pt2.y);
await page.waitForFunction(() => __viewer.wayfinding.destination?.name === 'Map waypoint' && __viewer.wayfinding.route);
{
  const end = await V(page, () => __viewer.minimap.routeEnd);
  check(end && Math.abs(end[1] - 3.05) < 0.01 && Math.abs((await pos(page)).y) < 0.01, 'the other tab sets an upstairs route without moving the player');
}

// --- pause overlay
await page.keyboard.press('Escape');
await sleep(200);
check((await V(page, () => __viewer.state)) === 'paused' && (await page.isVisible('#pause')), 'Esc shows the pause overlay');
await shot(page, '09-pause');
check(!(await page.locator('#quality, .about').count()), 'pause leaves out legacy quality and About controls');
await page.fill('#sens', '2');
await page.dispatchEvent('#sens', 'input');
check((await page.textContent('#sens-out')).startsWith('2.0'), 'sensitivity slider updates');
await page.click('#resume');
await sleep(800);
check((await V(page, () => __viewer.state)) === 'playing', 'Resume returns to play');

// --- frame times: stand still, then walk, at High with debug overlay on
await V(page, () => (__viewer.player.teleport(2.5, 0, 2.0), __viewer.setLook(0, 0), __viewer.applyQuality('high')));
await sleep(1500);
await V(page, () => __viewer.stats.reset());
await sleep(5000);
const idle = await V(page, () => __viewer.stats.summary(300));
await V(page, () => __viewer.stats.reset());
for (let i = 0; i < 8; i++) {
  await V(page, (a) => __viewer.setLook(a, 0), (i * Math.PI) / 4);
  await sleep(250);
  await page.keyboard.down('KeyW');
  await sleep(350);
  await page.keyboard.up('KeyW');
}
const moving = await V(page, () => __viewer.stats.summary(300));
const f = (s) => `${s.fps.toFixed(0)} fps, avg ${s.avg.toFixed(2)} ms, p95 ${s.p95.toFixed(2)} ms, max ${s.max.toFixed(1)} ms, cpu ${s.cpu.toFixed(2)} ms (${s.frames} frames)`;
console.log('FRAME idle  :', f(idle));
console.log('FRAME moving:', f(moving));
const dbg = await page.textContent('#debug');
console.log('debug overlay:\n' + dbg);
check(idle.frames > 100 && idle.fps > 50, 'idle frame rate >= 50 fps (vsync-bound)', f(idle));
check(/fps/.test(dbg) && /pos /.test(dbg) && /layer /.test(dbg) && /keys .* right -?\d/.test(dbg), 'debug overlay shows fps, position, layer, held keys and movement axes');
await shot(page, '10-debug');

// --- render pauses when the tab is hidden
{
  await V(page, () => {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await sleep(150);
  const c1 = await V(page, () => __viewer.stats.count);
  await sleep(600);
  const c2 = await V(page, () => __viewer.stats.count);
  await V(page, () => {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await sleep(500);
  const c3 = await V(page, () => __viewer.stats.count);
  check(c2 === c1 && c3 > 0, 'rendering stops while hidden and resumes after (stats reset on resume)', `${c1} -> ${c2} -> ${c3}`);
}

// --- Spark round trip: PLY -> SPZ -> load; must render the same orientation (convention probe)
{
  const r = await V(page, async () => {
    const { Spark, mesh } = __viewer;
    const { fileBytes } = await Spark.writeSpz(mesh.packedSplats, { maxSh: 0 });
    const m2 = new Spark.SplatMesh({ fileBytes, fileName: 'x.spz' });
    await m2.initialized;
    const bb1 = mesh.getBoundingBox();
    const bb2 = m2.getBoundingBox();
    const n1 = mesh.numSplats;
    const n2 = m2.numSplats;
    return { n1, n2, spzBytes: fileBytes.length, bb1: [bb1.min.toArray(), bb1.max.toArray()], bb2: [bb2.min.toArray(), bb2.max.toArray()] };
  });
  console.log('SPZ roundtrip:', JSON.stringify(r));
  const close = r.bb1.every((v, i) => v.every((c, k) => Math.abs(c - r.bb2[i][k]) < 0.05));
  check(r.n1 === r.n2 && close, 'SPZ re-encode of the scene decodes to the same splats and bounds');
}

await shot(page, '11-final');
check(errors.length === 0, 'no console errors during the run', errors.slice(0, 3).join(' | '));
await page.context().close();

/* ------------------------------------------------------------ error screens */
{
  const { page: p1, errors: e1 } = await open(`${base}?scene=does-not-exist`);
  await p1.waitForSelector('#error:not([hidden])', { timeout: 15000 });
  const t = await p1.textContent('#error-title');
  const m = await p1.textContent('#error-text');
  check(/not found/i.test(t) && m.includes('does-not-exist'), 'missing scene shows a clean message', `${t}: ${m}`);
  await shot(p1, '12-error-missing');
  await p1.context().close();
}
{
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 720 } });
  await ctx.addInitScript(() => delete window.WebGL2RenderingContext);
  const p2 = await ctx.newPage();
  await p2.goto(`${base}?scene=test-house`);
  await p2.waitForSelector('#error:not([hidden])', { timeout: 15000 });
  const t = await p2.textContent('#error-title');
  check(/WebGL/i.test(t), 'no WebGL2 shows a clean message', t);
  await ctx.close();
}
{
  const { context, page: p3 } = await open('about:blank');
  await p3.route('**/scene.ply', (r) => r.fulfill({ status: 500, body: 'boom' }));
  await p3.goto(`${base}?scene=test-house`);
  await p3.waitForSelector('#error:not([hidden])', { timeout: 15000 });
  const m = await p3.textContent('#error-text');
  check(/could not be downloaded|HTTP 500/.test(m), 'failed splat download shows a clean message', m);
  await context.close();
}
{
  const { context, page: p4, errors: e4 } = await open('about:blank');
  await p4.route('**/nav.bin', (r) => r.fulfill({ status: 404, body: 'nope' }));
  await p4.goto(`${base}?scene=test-house&debug=1`);
  await p4.waitForSelector('#error:not([hidden])', { timeout: 60000 });
  check((await p4.textContent('#error-title')) === 'Walking data unavailable', 'missing nav.bin shows a walking-data error');
  await context.close();
}

/* ------------------------------------------------------------ touch */
{
  const { context, page: t, errors: te } = await open(`${base}?scene=test-house&debug=1`, {
    viewport: { width: 844, height: 390 }, hasTouch: true, isMobile: true, deviceScaleFactor: 2,
  });
  await t.waitForSelector('#start:not([disabled])', { timeout: 60000 });
  check((await t.textContent('#start')) === 'Start', 'touch device: start button is ready');
  await t.tap('#start');
  await sleep(500);
  check(await t.isVisible('#touch'), 'touch controls visible');
  check((await V(t, () => __viewer.quality)) === 'low', 'touch device defaults to Low quality');
  await aimAtEntrance(t);
  await t.getByRole('button', { name: 'Entrance', exact: true }).tap();
  check(await t.isVisible('#place-info') && (await t.textContent('#place-title')) === 'Entrance', 'tapping a place label opens the same details as E');
  await t.tap('#place-close');
  // synthetic pointer drag on the left zone = joystick forward; right zone = look
  const moved = await V(t, async () => {
    const z = document.getElementById('touch-left');
    const ev = (type, x, y) => new PointerEvent(type, { pointerId: 7, pointerType: 'touch', clientX: x, clientY: y, bubbles: true });
    const p0 = { ...__viewer.player.pos };
    z.dispatchEvent(ev('pointerdown', 120, 300));
    z.dispatchEvent(ev('pointermove', 120, 250));
    await new Promise((r) => setTimeout(r, 900));
    z.dispatchEvent(ev('pointerup', 120, 250));
    const p1 = __viewer.player.pos;
    return Math.hypot(p1.x - p0.x, p1.z - p0.z);
  });
  check(moved > 0.4, 'virtual joystick moves the player', `${moved.toFixed(2)} m`);
  const yawChange = await V(t, async () => {
    const z = document.getElementById('touch-right');
    const ev = (type, x, y) => new PointerEvent(type, { pointerId: 8, pointerType: 'touch', clientX: x, clientY: y, bubbles: true });
    const y0 = __viewer.player.yaw;
    z.dispatchEvent(ev('pointerdown', 600, 200));
    z.dispatchEvent(ev('pointermove', 660, 200));
    z.dispatchEvent(ev('pointerup', 660, 200));
    return __viewer.player.yaw - y0;
  });
  check(Math.abs(yawChange) > 0.1, 'drag-to-look turns the camera', `${yawChange.toFixed(2)} rad`);
  check(await V(t, () => getComputedStyle(document.querySelector('#open-search kbd')).display === 'none'
    && document.getElementById('open-search').getBoundingClientRect().height >= 44),
  'touch: no keyboard badges, buttons at least 44 px tall');
  await t.tap('#touch-map');
  await t.waitForSelector('#map-canvas', { state: 'visible' });
  const pinch = await V(t, () => {
    const c = document.getElementById('map-canvas');
    const r = c.getBoundingClientRect();
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    const ev = (type, id, x) => new PointerEvent(type, { pointerId: id, pointerType: 'touch', isPrimary: id === 1, clientX: x, clientY: cy, buttons: 1, bubbles: true });
    const z0 = __viewer.minimap.zoom ?? 1;
    c.dispatchEvent(ev('pointerdown', 1, cx - 20));
    c.dispatchEvent(ev('pointerdown', 2, cx + 20));
    c.dispatchEvent(ev('pointermove', 1, cx - 60));
    c.dispatchEvent(ev('pointermove', 2, cx + 60));
    c.dispatchEvent(ev('pointerup', 1, cx - 60));
    c.dispatchEvent(ev('pointerup', 2, cx + 60));
    const routed = Boolean(__viewer.wayfinding.route);
    c.dispatchEvent(new MouseEvent('click', { clientX: cx + 60, clientY: cy, bubbles: true }));
    return { ratio: (__viewer.minimap.zoom ?? 1) / z0, waypoint: !routed && Boolean(__viewer.wayfinding.route), help: document.getElementById('map-help').textContent };
  });
  check(pinch.ratio > 2 && !pinch.waypoint && /Pinch/.test(pinch.help),
    'touch: two-finger pinch zooms the map and sets no waypoint', JSON.stringify(pinch));
  await t.tap('#map-close');
  await shot(t, '13-touch');
  check(te.length === 0, 'no console errors on touch', te.slice(0, 2).join(' | '));
  await context.close();
}

/* Walking controls must stay usable when the AR action is offered. */
{
  const { context, page: t } = await open('about:blank', {
    viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true,
  });
  await t.addInitScript(() => Object.defineProperty(navigator, 'xr', { value: { isSessionSupported: async () => true } }));
  await t.goto(`${base}?scene=test-house&debug=1`);
  await t.tap('#start');
  await V(t, () => __viewer.wayfinding.directions({ name: 'Stage via Auditorium 3011 side door', floor: 0, position: [10.65, 0, 2.85] }));
  await t.waitForSelector('#route-ar');
  for (const [width, height] of [[390, 844], [320, 568], [844, 390]]) {
    await t.setViewportSize({ width, height });
    const report = await V(t, () => {
      const r = (id) => document.getElementById(id).getBoundingClientRect();
      const panel = r('route-panel'), map = r('mini');
      const hit = (x, y) => document.elementFromPoint(innerWidth * x, innerHeight * y)?.id;
      return {
        separated: panel.top >= map.bottom || panel.right <= map.left,
        actions: ['route-guide', 'route-ar', 'route-clear'].every((id) => {
          const b = r(id);
          return b.width >= 44 && b.height >= 44 && b.left >= panel.left && b.right <= panel.right && b.bottom <= panel.bottom;
        }),
        walk: hit(0.16, 0.77), look: hit(0.82, 0.73),
      };
    });
    check(report.separated && report.actions && report.walk === 'touch-left' && report.look === 'touch-right',
      `touch: AR directions leave the map, joystick and camera unobstructed at ${width}×${height}`, JSON.stringify(report));
    await shot(t, `touch-route-${width}`);
  }
  await context.close();
}

/* ------------------------------------------------------------ optional scene data */
{
  const { context, page: t } = await open('about:blank');
  const external = [];
  t.on('request', (r) => {
    const url = new URL(r.url());
    if (url.protocol.startsWith('http') && url.origin !== new URL(base).origin) external.push(url.host);
  });
  await t.addInitScript(() => Object.defineProperty(navigator, 'xr', { value: { isSessionSupported: async () => true } }));
  await t.route('**/pois.json', (r) => r.fulfill({ json: [] }));
  await t.route('**/place_names.json', (r) => r.fulfill({ json: [
    { name: 'Help desk', floor: 0 }, { name: 'Help desk', floor: 0 }, { name: 'Help desk', floor: 1 },
  ] }));
  await t.goto(`${base}?scene=test-house&debug=1&lock=0&edit=1`);
  await t.click('#start');
  await t.keyboard.press('/');
  check(!external.length && await t.isHidden('#open-search') && await t.isHidden('#place-dialog'),
    'local viewer needs no remote requests and hides empty place search', external.join(', '));
  await V(t, () => __viewer.wayfinding.directions({ name: 'Waypoint', floor: 0, position: [9.1, 0, 1.45] }));
  check(await t.isVisible('#route-panel') && await t.isHidden('#route-ar'),
    'map directions work without named places and AR stays hidden without alignment marks');
  await t.keyboard.press('m');
  check(await t.isHidden('.legend') && !/pins/.test(await t.textContent('#map-help')), 'no pin legend on an empty floor');
  await t.keyboard.press('m');
  await t.keyboard.press('t');
  check(await t.locator('#poi-missing li').count() === 3, 'editor lists missing survey names on each floor');
  await t.click('#poi-new');
  await t.fill('#poi-name', 'HELP   desk');
  await t.click('#poi-form [type=submit]');
  const missing = await t.locator('#poi-missing li').allTextContents();
  check(missing.join() === 'Help desk · Ground floor,Help desk · First floor',
    'placing a name only clears one matching survey entry on the current floor');
  await t.click('#place-close');
  check(await t.isVisible('#open-search') && await t.isHidden('#route-ar'), 'one named place enables search but cannot align AR');
  await context.close();
}

/* ------------------------------------------------------------ operator map */
{
  const { context, page: t, errors } = await open('about:blank');
  const url = `${base}?scene=test-house&lock=0&debug=1`;
  const pin = { id: 'candidate', source: 'sign', name: 'Help desk', floor: 0, position: [1.5, 0, 1.2], category: 'facility', aliases: [] };
  await t.route('**/place_names.json', (r) => r.fulfill({ json: [{ name: 'Help desk', floor: 1 }] }));
  await t.route('**/suggestions.json', (r) => r.fulfill({ json: [pin, {
    ...pin, name: '  Welcome  room ', position: [4.6, 0, 2.34], id: 'near-existing',
  }] }));
  const scenePlaces = () => V(t, () => __viewer.wayfinding.placed);
  const mapPoint = (x, z) => V(t, ([x, z]) => {
    const map = __viewer.editorMap, v = map.bigView;
    const c = map.els.big, r = c.getBoundingClientRect();
    return [r.left + (v.a * x + v.c * z + v.e) * r.width / c.width,
      r.top + (v.b * x + v.d * z + v.f) * r.height / c.height];
  }, [x, z]);
  await t.goto(url + '&edit=1');
  await t.click('#start');
  await t.keyboard.press('m');
  await t.click('#map-tabs button[data-i="1"]');
  await t.click('#map-editor');
  check(await V(t, () => __viewer.editorMap.bigView.li === 1) && await t.isHidden('#poi-move'),
    'operator map opens on the viewed floor even while the walker is downstairs');
  const beforeRuler = await scenePlaces();
  await t.click('#poi-measure');
  await t.mouse.click(...await mapPoint(1.5, 2));
  await t.mouse.click(...await mapPoint(4.5, 2));
  await t.click('#poi-zoom-in');
  const length = parseFloat(await t.innerText('#poi-map-help'));
  check(Math.abs(length - 3) < 0.05 && JSON.stringify(beforeRuler) === JSON.stringify(await scenePlaces()),
    'measuring two points survives zoom without changing any entrance', length);
  await t.click('#poi-fit');
  await t.click('#poi-measure');
  await t.click('#poi-missing button');
  check(await t.inputValue('#poi-name') === 'Help desk' && await t.isDisabled('#poi-floors button:first-child'),
    'choosing a missing survey name sets and locks its requested floor');
  await t.mouse.click(...await mapPoint(3.27, 2.2));
  check((await t.innerText('#poi-location')).includes('First floor') && await t.inputValue('#poi-name') === 'Help desk',
    'an existing pin cannot intercept placement of a nearby survey name');
  await t.click('#poi-cancel');
  await t.click('#poi-missing button');
  await t.mouse.click(...await mapPoint(4.8, 2.2));
  await t.fill('#poi-aliases', 'Information, स्वागत');
  await t.click('#place-close');
  check(await t.isVisible('#poi-form') && await t.isDisabled('#poi-export'), 'an unfinished place cannot be dropped or exported by mistake');
  await t.click('#poi-save');
  const placed = (await scenePlaces()).find((p) => p.name === 'Help desk');
  check(placed?.floor === 1 && placed.position[1] === 3.05 && placed.aliases[1] === 'स्वागत' &&
    await t.isHidden('#poi-missing'), 'a named map pin has the exact walkable height and clears only its own floor');
  await t.click('#poi-cancel');
  await t.mouse.move(...await mapPoint(4.8, 2.2));
  await t.mouse.down();
  await t.mouse.move(...await mapPoint(1.5, 3.1), { steps: 4 });
  await t.mouse.up();
  await t.fill('#poi-name', 'Visitor desk');
  await t.click('#poi-save');
  const moved = (await scenePlaces()).find((p) => p.id === placed.id);
  check(moved.name === 'Visitor desk' && Math.abs(moved.position[0] - 1.5) < 0.04 &&
    Math.abs(moved.position[2] - 3.1) < 0.04, 'dragging and renaming a pin keeps its ID');
  await t.click('#poi-delete');
  await t.click('#poi-undo');
  check((await scenePlaces()).some((p) => p.name === 'Visitor desk'), 'Undo restores a deleted place');
  await t.click('#poi-undo');
  check((await scenePlaces()).some((p) => p.name === 'Help desk' && p.position[0] > 4.7),
    'Undo restores the previous name and location together');
  await t.click('#poi-suggestions summary');
  check(await t.locator('#poi-suggestion-list li').count() === 1, 'a nearby detection of an existing door is suppressed');
  await t.getByRole('button', { name: 'Review', exact: true }).click();
  check(await t.isVisible('#poi-review') && !(await scenePlaces()).some((p) => p.id === pin.id),
    'reviewing a suggestion does not create a destination');
  await t.click('#poi-save');
  check((await scenePlaces()).some((p) => p.id === pin.id && p.floor === 0 && !p.source),
    'saving a reviewed suggestion creates a regular pin on its own floor');
  await t.click('#poi-undo');
  await t.getByRole('button', { name: 'Dismiss', exact: true }).click();
  await t.click('#poi-undo');
  check(await t.isVisible('#poi-suggestion-list'), 'both approval and dismissal can be undone');
  const exported = t.waitForEvent('download');
  await t.click('#poi-export');
  const saved = await json(await (await exported).createReadStream());
  check(saved.some((p) => p.id === placed.id) && !saved.some((p) => p.id === pin.id), 'export excludes unconfirmed suggestions');
  await t.click('#poi-reset');
  await t.click('#poi-undo');
  await t.reload();
  await t.click('#start');
  check((await scenePlaces()).some((p) => p.id === placed.id), 'the operator can recover a reset draft and reopen it after reload');
  await t.goto(url);
  await t.click('#start');
  await t.keyboard.press('t');
  check(!(await scenePlaces()).some((p) => p.id === placed.id) && await t.isHidden('#place-dialog'),
    'visitor mode ignores the draft in the same browser and T has no effect');
  await t.route('**/pois.json', (r) => r.fulfill({ json: saved }));
  await t.reload();
  await t.click('#start');
  await t.keyboard.press('/');
  await t.fill('#place-query', 'Information');
  check((await t.textContent('#place-results')).includes('Help desk') && await t.isHidden('#search-edit'),
    'the exported file makes the pin searchable for visitors without editor controls');
  await V(t, () => {
    const old = { id: 'old-pin', name: 'Old room', category: 'room', aliases: [], floor: 4, position: [1, 12, 2] };
    localStorage.setItem(__viewer.wayfinding.store.key, JSON.stringify([[old.id, old]]));
  });
  await t.goto(url + '&edit=1');
  await t.click('#start');
  await t.keyboard.press('t');
  await t.selectOption('#poi-select', 'old-pin');
  check(await t.isVisible('#poi-review') && await t.isHidden('#poi-visit'),
    'an older draft with a missing floor can be repaired without visiting an invalid location');
  await t.click('#poi-move');
  await t.click('#poi-save');
  check((await scenePlaces()).some((p) => p.id === 'old-pin' && p.floor === 0), 'a stale pin can be placed back at the operator');
  await t.addInitScript(() => Object.defineProperty(window, 'localStorage', { get() { throw new Error('denied'); } }));
  await t.reload();
  await t.click('#start');
  await t.keyboard.press('t');
  await t.click('#poi-new');
  await t.fill('#poi-name', 'In memory');
  await t.click('#poi-save');
  check(/this tab only/.test(await t.textContent('#place-status')) && await t.isEnabled('#poi-export'),
    'blocked browser storage surfaces a warning and leaves export available');
  check(!errors.length, 'no console errors during place editing', errors.join(' | '));
  await context.close();
}

/* ------------------------------------------------------------ door review */
{
  const { context, page: t, errors } = await open('about:blank');
  const draft = { id: 'desk', name: 'Desk', category: 'facility', position: null, floor: null, aliases: [] };
  await t.route('**/pois.json', async (r) => {
    const list = await (await r.fetch()).json();
    Object.assign(list[0], { capture_mark: 'M3', capture_name_source: 'ocr' });
    await r.fulfill({ json: [...list, draft] });
  });
  await t.route('**/plan_fit.json', (r) => r.fulfill({ json: { floors: [
    { floor: 'GF', floor_index: 0, places: [{ id: 'welcome-room', flagged: true }] },
  ] } }));
  await t.route('**/suggestions.json', (r) => r.fulfill({ json: [
    { ...draft, id: 'sign-3', source: 'sign', position: [1.5, 0, 1.2], floor: 0 },
  ] }));
  const count = () => t.locator('#poi-plan-checks li').count();
  const openEditor = async () => {
    await t.click('#start');
    await t.keyboard.press('t');
  };
  await t.goto(`${base}?scene=test-house&lock=0&edit=1`);
  await openEditor();
  await t.selectOption('#poi-select', 'entrance');
  await t.fill('#poi-name', 'West entrance');
  await t.click('#poi-save');
  check(await count() === 2, 'editing a capture name alone does not certify the door');
  await t.check('#poi-checked');
  await t.click('#poi-save');
  check(await count() === 1, 'a confirmed capture pin clears its own review');
  await t.selectOption('#poi-select', 'welcome-room');
  await t.click('#poi-move');
  await t.check('#poi-checked');
  await t.click('#poi-save');
  check(await t.isHidden('#poi-checks'), 'a corrected plan pin clears its review after confirmation');
  await t.fill('#poi-name', 'Changed again');
  await t.click('#poi-save');
  check(await count() === 1, 'renaming a checked door brings it back for review');
  await t.click('#poi-undo');
  await t.click('#poi-suggestions summary');
  await t.getByRole('button', { name: 'Review', exact: true }).click();
  await t.fill('#poi-name', 'Information desk');
  await t.click('#poi-save');
  const exporting = t.waitForEvent('download');
  await t.click('#poi-export');
  const saved = await json(await (await exporting).createReadStream());
  const entry = saved.find((p) => p.id === 'entrance');
  check(entry.capture_mark === 'M3' && entry.capture_name_source === 'ocr' &&
    !/to check/.test(await t.textContent('#place-status')), 'export keeps provenance and removes completed checks from the count');
  await t.reload();
  await openEditor();
  check(!await count() && await t.isHidden('#poi-suggestions'), 'door checks and a renamed suggestion survive draft reload');
  await t.route('**/pois.json', (r) => r.fulfill({ json: saved }));
  await t.evaluate(() => localStorage.clear());
  await t.reload();
  await openEditor();
  check(!await count() && await t.isHidden('#poi-suggestions') && saved.some((p) => p.id === draft.id && p.name === 'Information desk'),
    'a fresh browser reads the completed reviews from the exported list, including a suggestion matched to an unplaced name');
  check(!errors.length, 'no console errors during door review', errors.join(' | '));
  await context.close();
}

/* ------------------------------------------------------------ optional lift */
{
  const { context, page: t } = await open('about:blank');
  await t.route('**/pois.json', async (r) => {
    const places = await (await r.fetch()).json();
    const lift = { name: 'East lift', lift: 'east', aliases: [], category: 'facility' };
    await r.fulfill({ json: [...places,
      { ...lift, id: 'lower', floor: 0, position: [2.5, 0, 2.3] },
      { ...lift, id: 'upper', floor: 1, position: [4.8, 3.05, 2.2] }] });
  });
  await t.goto(`${base}?scene=test-house&lock=0&debug=1`);
  await t.click('#start');
  await t.keyboard.press('/');
  await t.fill('#place-query', 'Entrance');
  check(await t.isHidden('#search-lift'), 'same-floor routes have no lift button');
  await t.fill('#place-query', 'Reading Room');
  await t.click('#search-lift');
  await t.waitForSelector('#transfer-continue');
  check((await pos(t)).y === 0 && /East lift.*First floor/.test(await t.textContent('#place-title')),
    'at the lift, wait for explicit confirmation before changing floors');
  await t.click('#transfer-continue');
  await t.waitForFunction(() => __viewer.wayfinding.route?.exact);
  check((await pos(t)).y === 3.05 && await V(t, () => __viewer.wayfinding.destination.id === 'reading-room'),
    'walking directions resume at the selected lift exit toward the original goal');
  await context.close();
}

/* ------------------------------------------------------------ two views of a doorway */
{
  const { context, page: t, errors } = await open('about:blank', {
    viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true,
  });
  const gallery = 'test-gallery';
  const requests = [];
  t.on('request', (req) => {
    if (req.url().includes('/test-gallery/scene.ply')) requests.push(req.method());
  });
  await t.addInitScript(() => Object.defineProperty(navigator, 'connection', {
    value: { effectiveType: '4g', downlink: 10, saveData: false },
  }));
  const door = {
    id: 'side-door', name: 'Gallery entrance', position: [4.6, 0, 2.35], entryYaw: 0,
    floor: 0, aliases: [], category: 'facility',
    connection: { scene: gallery, entry: 'inside', name: 'Gallery', action: 'Enter gallery' },
  };
  const inside = {
    ...door, id: 'inside', name: 'Gallery exit', position: [2.5, 0, 0.95], entryYaw: Math.PI,
    connection: { scene: 'test-house', entry: door.id, name: 'Lobby', action: 'Exit gallery' },
  };
  const goal = { id: 'stage', name: 'Stage', position: [4.6, 0, 2.35], floor: 0, aliases: [], category: 'item' };
  await t.route('**/scenes/index.json', (r) => r.fulfill({ json: [{ id: 'test-house' }, { id: gallery }] }));
  await t.route('**/scenes/test-house/pois.json', (r) => r.fulfill({ json: [door] }));
  let release;
  const waitForOpening = new Promise((resolve) => { release = resolve; });
  await t.route('**/scenes/test-gallery/**', async (r) => {
    const url = r.request().url().replace('/test-gallery/', '/test-house/');
    if (url.endsWith('pois.json')) return r.fulfill({ json: [inside, goal] });
    if (url.endsWith('manifest.json')) {
      const data = await (await r.fetch({ url })).json();
      return r.fulfill({ json: {
        ...data, name: 'Gallery exhibition hall', background: '#979290', verticalFov: 57,
        splatScale: 0.99, splatPosition: [0.1, -0.04, 0.02], showWalkway: false,
      } });
    }
    if (url.endsWith('tour.json')) await waitForOpening;
    return r.continue({ url });
  });
  await t.goto(`${base}?scene=test-house&debug=1&lock=0`);
  await t.waitForSelector('#start:enabled');
  await t.waitForFunction(() => __viewer.wayfinding.doors.length);
  check(!requests.length, 'the landing screen loads no model from the next room');
  await t.click('#start');
  await V(t, () => {
    const { renderer, mesh, meshes, spark } = __viewer;
    const gl = renderer.getContext();
    window.addEventListener('pagehide', () => {
      const released = spark.isDisposed && !mesh.packedSplats && !meshes.length && gl.isContextLost();
      sessionStorage.setItem('test-release', String(released));
    });
  });
  await t.keyboard.press('m');
  await t.waitForSelector('#map-areas:not([hidden])');
  const areaTabs = await t.locator('#map-areas button').allTextContents();
  await t.locator('#map-areas button').nth(1).tap();
  check(areaTabs.length === 2 && /directions through Gallery entrance/.test(await t.textContent('#map-help')) &&
    await V(t, () => __viewer.mapAreas[0].map.pois.flat().some((p) => p.id === 'stage')),
    'the map shows the area behind the door as its own tab, with its places');
  await t.keyboard.press('m');
  await t.waitForFunction(() => __viewer.state === 'playing');
  await t.tap('#open-search');
  await t.fill('#place-query', 'stage');
  check(/via Gallery entrance/.test(await t.textContent('#place-results')) && await t.isHidden('#search-jump'),
    'linked search names the doorway and offers no jumps between unrelated coordinates');
  await t.tap('#search-route');
  await t.waitForFunction(() => __viewer.wayfinding.route?.exact);
  check(await V(t, () => __viewer.wayfinding.destination.id === 'side-door') && await t.isHidden('#doorway'),
    'the first walk targets the local side door');
  await t.tap('#route-guide');
  await t.waitForSelector('#transfer-continue');
  check(await t.textContent('#transfer-continue') === 'Enter gallery' && /Stage/.test(await t.textContent('#transfer-note')),
    'guided walking stops at the threshold for an explicit crossing');
  await t.waitForFunction(async () => !!await caches.match(new URL('./.namma-door', location.href).href));
  check(requests.join() === 'GET' && await V(t, () => __viewer.meshes.length === 1),
    'the background fetch keeps the gallery compressed and off the GPU');
  await t.keyboard.press('Escape');
  await t.waitForSelector('#doorway');
  check(/Stage/.test(await t.textContent('#doorway')), 'dismissing the prompt retains the destination at this door');
  await t.keyboard.press('e');
  await t.waitForURL('**/?scene=test-gallery&**');
  await t.waitForFunction(() => document.getElementById('scene-name').textContent === 'Opening Gallery exhibition hall');
  check(await t.isHidden('#loading .controls') && await t.isHidden('#start') && await t.isHidden('#loading .touch-note'),
    'the crossing shows the next area without repeating startup controls');
  release();
  await t.waitForFunction(() => window.__viewer?.manifest.id === 'test-gallery' && __viewer.wayfinding.route?.exact);
  const entry = await pos(t);
  check(await V(t, () => {
    const { mesh, renderer, THREE, camera, wayfinding } = __viewer;
    return mesh.position.distanceTo(new THREE.Vector3(0.1, -0.04, 0.02)) < 1e-7 &&
      mesh.scale.equals(new THREE.Vector3(0.99, 0.99, 0.99)) && camera.fov === 57 &&
      renderer.getClearColor(new THREE.Color()).getHexString() === '979290' && __viewer.floorMode === 'off';
  }), 'the new room applies its own mesh alignment and view settings, leaving routes in world coordinates');
  check(requests.join() === 'GET,HEAD' && await V(t, () => sessionStorage.getItem('test-release') === 'true'),
    'crossing releases the old GPU context and reuses the gallery after a version check');
  check(entry.x === 2.5 && entry.z === 0.95 && entry.yaw === Math.PI &&
    new URL(t.url()).searchParams.get('poi') === 'stage' && await V(t, () => __viewer.wayfinding.destination.id === 'stage') &&
    await t.textContent('#floor-flash') === 'Gallery exhibition hall',
    'Escape then E enters the named area at the given heading and continues to the stage');
  const label = await t.locator('#floor-flash').boundingBox();
  const mini = await t.locator('#mini').boundingBox();
  check(label.x + label.width < mini.x || label.y > mini.y + mini.height, 'the arrival label leaves the map clear');
  await t.tap('#route-clear');
  await t.waitForFunction(() => __viewer.wayfinding.doors.length);
  check(await t.isHidden('#doorway'), 'arriving facing into a room never asks to turn straight back');
  await V(t, () => __viewer.setLook(0));
  await t.waitForSelector('#doorway');
  check(/Exit gallery/.test(await t.textContent('#doorway')) && (await t.locator('#doorway').boundingBox()).height >= 44,
    'turning to face the door offers a reachable exit control while exploring on a phone');
  await t.tap('#doorway');
  await t.waitForFunction(() => window.__viewer?.manifest.id === 'test-house' && __viewer.state === 'playing');
  const returnPoint = await pos(t);
  check(returnPoint.x === 4.6 && returnPoint.z === 2.35 && !errors.length,
    'the exit returns to the surveyed pin on the other side', errors.join(' | '));
  await t.waitForFunction(() => __viewer.wayfinding.doors.length);
  const chooseStage = async () => {
    await t.tap('#open-search');
    await t.fill('#place-query', 'stage');
    await t.tap('#search-route');
    await t.waitForSelector('#transfer-continue');
  };
  await chooseStage();
  await t.tap('#place-close');
  await t.waitForSelector('#doorway');
  check(/Stage/.test(await t.textContent('#doorway')), 'closing the prompt keeps the selected destination even when facing away');
  await chooseStage();
  await t.tap('#transfer-cancel');
  await V(t, () => __viewer.setLook(Math.PI));
  await t.waitForSelector('#doorway');
  check(!/Stage/.test(await t.textContent('#doorway')), 'cancelling directions clears the previous destination');
  await chooseStage();
  await t.tap('#transfer-continue');
  await t.waitForFunction(() => window.__viewer?.manifest.id === 'test-gallery' && __viewer.wayfinding.route?.exact);
  check(await V(t, () => __viewer.wayfinding.destination.id === 'stage') && !errors.length,
    'tapping Continue also preserves the destination', errors.join(' | '));
  await context.close();
}

/* ------------------------------------------------------------ one map for the whole venue */
{
  const { context, page: t, errors } = await open('about:blank');
  const gallery = 'test-gallery';
  const door = {
    id: 'side-door', name: 'Gallery entrance', position: [4.6, 0, 2.35], entryYaw: 0,
    floor: 0, aliases: [], category: 'facility',
    connection: { scene: gallery, entry: 'inside', name: 'Gallery', action: 'Enter gallery' },
  };
  const inside = {
    ...door, id: 'inside', name: 'Gallery exit', position: [2.5, 0, 0.95], entryYaw: Math.PI,
    connection: { scene: 'test-house', entry: door.id, name: 'Lobby', action: 'Exit gallery' },
  };
  const goal = { id: 'stage', name: 'Stage', position: [4.6, 0, 2.35], floor: 0, aliases: [], category: 'item' };
  // The door's photo planes on each side place the gallery on this map.
  const plane = (id, a, b) => ({ texture: `${id}-plane.jpg`, corners: [[a[0], 2, a[1]], [b[0], 2, b[1]], [a[0], 0, a[1]], [b[0], 0, b[1]]], uv: [[0, 1], [1, 1], [0, 0], [1, 0]] });
  await t.route('**/scenes/index.json', (r) => r.fulfill({ json: [{ id: 'test-house' }, { id: gallery }] }));
  await t.route('**/scenes/test-house/pois.json', (r) => r.fulfill({ json: [door] }));
  await t.route('**/scenes/test-house/manifest.json', async (r) => {
    const data = await (await r.fetch()).json();
    return r.fulfill({ json: { ...data, surfaces: [plane('side-door', [5, 1.9], [5, 2.8])] } });
  });
  await t.route('**/scenes/test-gallery/**', async (r) => {
    const url = r.request().url().replace('/test-gallery/', '/test-house/');
    if (url.endsWith('pois.json')) return r.fulfill({ json: [inside, goal] });
    if (url.endsWith('manifest.json')) {
      const data = await (await r.fetch({ url })).json();
      return r.fulfill({ json: { ...data, name: 'Gallery exhibition hall', surfaces: [plane('inside', [2, 0.5], [3, 0.5])] } });
    }
    return r.continue({ url });
  });
  await t.goto(`${base}?scene=test-house&debug=1&lock=0`);
  await t.waitForSelector('#start:enabled');
  await t.click('#start');
  await t.waitForFunction(() => __viewer.wayfinding.doors.length && __viewer.minimap.joined.length);
  await t.keyboard.press('m');
  await t.waitForFunction(() => __viewer.state === 'map');
  const stage = await V(t, () => {
    const { minimap } = __viewer, v = minimap.bigView, cv = document.querySelector('#map-canvas');
    const poi = minimap.bigPois(v.li).find((p) => p.id === 'stage');
    const r = cv.getBoundingClientRect(), k = cv.width / r.width;
    const [x, , z] = poi.position;
    return { x: r.left + (v.a * x + v.c * z + v.e) / k, y: r.top + (v.b * x + v.d * z + v.f) / k, at: poi.position };
  });
  check(await t.isHidden('#map-areas') && /Select a place in test-gallery for directions/.test(await t.textContent('#map-help')) &&
    Math.abs(stage.at[0] - 7) < 0.05 && Math.abs(stage.at[2] - 0.25) < 0.05,
    'one map shows the area behind the door in place beyond it, with no tabs', JSON.stringify(stage.at));
  await t.mouse.click(stage.x, stage.y);
  await t.waitForFunction(() => __viewer.state !== 'map');
  check(await V(t, () => __viewer.wayfinding.destination?.id === 'side-door' && __viewer.wayfinding.transfer?.goal?.id === 'stage') && !errors.length,
    'selecting a place behind the door gives directions through it', errors.join(' | '));
  await context.close();
}

/* ------------------------------------------------------------ linked entrance and delayed floor */
{
  const { context, page: t, errors } = await open('about:blank');
  let release;
  const pending = new Promise((resolve) => { release = resolve; });
  await t.route('**/manifest.json', async (r) => {
    const manifest = await (await r.fetch()).json();
    await r.fulfill({ json: { ...manifest, storeySplats: ['ground.ply', manifest.splat] } });
  });
  await t.route('**/ground.ply', async (r) => {
    await pending;
    await r.continue({ url: r.request().url().replace('ground.ply', 'scene.ply') });
  });
  await t.goto(`${base}?scene=test-house&debug=1&lock=0&entry=reading-room&poi=entrance`);
  await t.click('#start');
  await t.waitForFunction(() => __viewer.wayfinding.destination?.id === 'entrance');
  const start = await pos(t);
  check(start.x === 3.15 && start.y === 3.05 && start.z === 2.2 && await V(t, () => __viewer.mesh === __viewer.meshes[1]),
    'a published upstairs entrance starts at the pin with directions while downstairs is still loading');
  await t.keyboard.press('/');
  await t.fill('#place-query', 'Entrance');
  await t.click('#search-jump');
  await t.waitForFunction(() => __viewer.state === 'loading');
  const waiting = await pos(t);
  await t.keyboard.down('w');
  await sleep(150);
  await t.keyboard.up('w');
  check(/Ground floor/.test(await t.textContent('#bar-text')) && waiting.z === (await pos(t)).z,
    'a jump waits for the named floor and cannot walk through it while loading');
  release();
  await t.waitForFunction(() => __viewer.state === 'playing');
  check(await V(t, () => __viewer.meshes[0].visible && !__viewer.meshes[1].visible) && !errors.length,
    'the requested floor becomes visible and play resumes automatically', errors.join(' | '));
  await t.goto(`${base}?scene=test-house&entry=missing`);
  await t.waitForSelector('#error:not([hidden])');
  check(await t.textContent('#error-title') === 'Entrance unavailable', 'a broken entrance link never starts at the default spawn');
  await context.close();
}

/* ------------------------------------------------------------ hands-free tour */
{
  const { context, page: t, errors } = await open('about:blank');
  await t.route('**/tour.json', (r) => r.fulfill({ json: {
    step: 1, points: [[2.5, 1.4, 2, 0, 0], [2.5, 1.4, 1, 0, 0]],
  } }));
  await t.goto(`${base}?scene=test-house&debug=1&lock=0&tour=1`);
  await t.click('#start');
  await t.waitForFunction(() => __viewer.player.pos.z < 1.7);
  await t.keyboard.press('/');
  check(await t.isHidden('#place-dialog') && await t.isHidden('#wayfinding-tools'),
    'a supplied tour plays hands-free without navigation overlays');
  check(errors.length === 0, 'no console errors during the tour', errors.join(' | '));
  await context.close();
}

await browser.close();
console.log(`focus/lock recoveries during the run: ${recovered}`);
console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
