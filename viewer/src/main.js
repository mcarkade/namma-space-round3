import * as THREE from 'three';
import * as Spark from '@sparkjsdev/spark';
import { SparkRenderer, SplatMesh } from '@sparkjsdev/spark';
import { Player } from './player.js';
import { addSurfaces } from './surfaces.js';
import { nearestFloorIndex } from './nav.js';
import { Input } from './input.js';
import { bindMapInput } from './map-input.js';
import { Minimap } from './minimap.js';
import { doorLink, invertLink } from './transfers.js';
import { loadPlanFit, loadPlanImage } from './plan-fit.js';
import { FrameStats } from './stats.js';
import { PRESETS, ORDER, detectPreset, describeGpu, pixelRatio } from './quality.js';
import { loadSettings, saveSettings } from './settings.js';
import { setVoice, voiceAvailable } from './voice.js';
import { ViewerError, resolveSceneId, loadSceneList, loadManifest, loadNav, loadDoorways, fetchBytes } from './scene.js';
import { $, showScreen, setLoading, showError, toast, flashFloor, mb } from './ui.js';
import { PoiStore } from './pois.js';
import { NavigationUi, canShareQr } from './navigation-ui.js';
import { Wayfinding } from './wayfinding.js';
import { ArNavigation, arSupported } from './ar.js';
import { alignmentPair } from './ar-places.js';
import { Guide } from './guide.js';
import { handOff, nextDoor, stopWarmup, takeModel, warmDoor } from './door-cache.js';

const params = new URLSearchParams(location.search);
const DEBUG = params.get('debug') === '1';
const EDIT = params.get('edit') === '1'; // place editing is for authors; visitors never see it
const NO_LOCK = params.get('lock') === '0'; // test hook: look by dragging, never capture the mouse
const TOUR = params.get('tour') === '1'; // hands-free walk along the filmed path (for recording the demo)
const TOUR_SPEED = 0.8; // m/s
const IS_TOUCH = matchMedia('(pointer: coarse)').matches && 'ontouchstart' in window;
const BASE_LOOK = 0.0022; // rad per mouse pixel at sensitivity 1
const FOV = 70;

/** 'loading' | 'menu' (loaded, waiting for click) | 'playing' | 'paused' | 'map' | 'error' */
let state = 'loading';
let renderer, camera, scene, spark, mesh, player, input, minimap, manifest, nav;
const meshes = [], floorLoads = []; // indexed by storey, or just 0 for a single model
let wayfinding, navigationUi;
let navigationUnlockPending = false;
const stats = new FrameStats();
const settings = loadSettings();
let quality = 'medium';
let qualityMode = settings.quality ?? 'auto'; // 'auto' steps down on slow frames; a named preset stays put
let sensitivity = settings.sensitivity ?? 1;
let mapLevel = 0;
let mapArea = null; // null: this area on the big map; else an index into mapAreas
let mapAreas = []; // { name, door, map, link }: the areas behind doors
let venueMap = false; // true: they are drawn in place on this area's map, so no tabs
let lastLevel = null;
let framesRendered = 0;
let tour = null;
let tourAt = 0; // index into tour.points, fractional
let walkway = []; // tour.json points [x, eyeY, z, yaw, pitch] along the filmed path
let stuckFor = 0; // seconds of movement input without movement
let linkedPlace = null; // ?poi=<id>: directions to it start when the visitor enters
let arNavigation = null;
let arActive = false; // the 3D view is paused while AR directions run
let canOpenAr = false;
let removeSurfaces;
let guide = null; // "Guide me": walks the route hands-free until the visitor moves, looks or clears it
let guideLook = 0; // px of mouse or touch look since the guide started; a deliberate look takes over
let guideStuck = 0; // s the guided walker has pressed forward without moving
let released = false;
let warmAfter = Infinity;
let unlockedAt = -Infinity; // when the mouse was last released by Escape or focus loss
let blurAt = -Infinity;
let cycleFloor = () => {};
let floorMode = 'moving'; // walkable-floor tint: 'moving' (while walking), 'always' or 'off'; B shows it while held
const FLOOR_MODES = ['moving', 'always', 'off'];
const FLOOR_TOASTS = {
  moving: 'Walkable floor: shown while you move',
  always: 'Walkable floor: always on',
  off: 'Walkable floor: off. Hold B to see it',
};

boot().catch(fatal);
window.addEventListener('unhandledrejection', (e) => state === 'loading' && fatal(e.reason));
window.addEventListener('error', (e) => state === 'loading' && fatal(e.error ?? new Error(e.message)));
$('error-reload').addEventListener('click', () => location.reload());
window.addEventListener('pagehide', releaseScene);
window.addEventListener('pageshow', () => { if (released) location.reload(); });

function releaseScene() {
  if (!renderer || released) return;
  released = true;
  stopWarmup();
  renderer.setAnimationLoop(null);
  window.removeEventListener('resize', onResize);
  wayfinding?.worker?.terminate();
  wayfinding?.floorTint.dispose();
  for (const line of wayfinding?.routeGroup.children ?? []) line.geometry.dispose();
  wayfinding?.routeGroup.children[0]?.material.dispose();
  spark?.dispose();
  removeSurfaces?.();
  for (const m of meshes) m?.dispose();
  meshes.length = floorLoads.length = 0;
  mesh = null;
  scene?.clear();
  renderer.dispose();
  renderer.forceContextLoss();
}

function fatal(err) {
  console.error('[viewer]', err);
  state = 'error';
  renderer?.setAnimationLoop(null);
  if (document.pointerLockElement) document.exitPointerLock();
  if (navigationUi?.open) navigationUi.dialog.close();
  if (err instanceof ViewerError) showError(err.title, err.message);
  else showError('Something went wrong', 'The viewer hit an unexpected problem. Reloading usually fixes it.');
}

/* ------------------------------------------------------------------ boot */

async function boot() {
  const entryId = TOUR ? null : params.get('entry');
  const crossing = entryId !== null && params.get('door') === '1';
  $('loading').classList.toggle('crossing', crossing);
  setLoading({ text: 'Starting…', fraction: null, ready: false });
  createRenderer();

  const id = await resolveSceneId(params);
  manifest = await loadManifest(id);
  renderer.setClearColor(manifest.background, 1);
  camera.fov = manifest.verticalFov ?? FOV;
  camera.updateProjectionMatrix();
  applyQuality(qualityMode === 'auto' ? detectPreset(renderer.getContext()) : qualityMode);
  removeSurfaces = addSurfaces(scene, manifest);
  const sceneList = loadSceneList();
  sceneList.then((list) => showSceneList(list, id));
  const optionalList = (file) => fetch(`${manifest.base}/${file}`)
    .then((r) => r.ok ? r.json() : [])
    .then((data) => Array.isArray(data) ? data : [])
    .catch(() => []);
  // A fresh reconstruction can reuse the same URL but have different coordinates.
  const storeRequest = optionalList('pois.json').then((list) =>
    new PoiStore(id, list, EDIT ? undefined : () => null, manifest.gridId));
  const planRequest = loadPlanFit(manifest);
  const suggestionsRequest = EDIT && optionalList('suggestions.json');
  const namesRequest = EDIT && optionalList('place_names.json');
  setLoading({ name: crossing ? `Opening ${manifest.name}` : manifest.name, text: 'Opening model…', fraction: null });
  const entry = entryId === null ? null : (await storeRequest).shipped.get(entryId);
  if (entryId !== null && !entry?.position) {
    throw new ViewerError('Entrance unavailable', 'This entrance is missing from the published map. Check the link.');
  }
  const start = entry?.position ?? manifest.spawn.position;
  const first = manifest.splats.length === 1 ? 0 : nearestFloorIndex(manifest.floors, start[1]);
  const [loadedNav, walked, firstMesh] = await Promise.all([
    loadNav(manifest),
    fetch(`${manifest.base}/tour.json`).then((r) => (r.ok ? r.json() : null)).catch(() => null),
    prepareFloor(first, (loaded, total) => setLoading({
      text: total ? `${mb(loaded)} of ${mb(total)} MB` : `${mb(loaded)} MB`,
      fraction: total ? Math.min(loaded / total, 1) : null,
    }), crossing),
  ]);
  nav = loadedNav;
  walkway = Array.isArray(walked?.points) ? walked.points : [];
  if (TOUR && walkway.length > 1) tour = walked;
  document.body.classList.toggle('can-edit', EDIT && !tour);

  setLoading({ text: 'Drawing the scene…', fraction: null });
  player = new Player({ nav, eyeHeight: manifest.eyeHeight, spawn: manifest.spawn });
  if (entry) {
    const [x, y, z] = start;
    if (!manifest.floors[entry.floor] || nearestFloorIndex(manifest.floors, y) !== entry.floor ||
        nav.stand(x, z, y, 0, 0) !== y || !player.teleport(x, y, z)) {
      throw new ViewerError('Entrance unavailable', `${entry.name} is not on walkable ground on its floor.`);
    }
    if (Number.isFinite(entry.entryYaw)) player.yaw = entry.entryYaw;
  }
  selectFloor(firstMesh);
  input = new Input({
    isActive: () => state === 'playing' && !navigationUi?.open,
    view: renderer.domElement,
    onLook: (dx, dy) => {
      if (guide && (guideLook += Math.abs(dx) + Math.abs(dy)) > 40) stopGuide();
      if (!guide) player.look(dx, dy, BASE_LOOK * sensitivity);
    },
  });
  minimap = new Minimap(nav, manifest.floors, { small: $('mini-canvas'), big: $('map-canvas') });
  if (!tour) {
    wayfinding = new Wayfinding({
      player, minimap, camera, scene, store: await storeRequest,
      notices: manifest.notices,
      redrawMap: () => state === 'map' && drawMap(),
      onPin: (poi) => state === 'playing' && navigationUi.openInfo(poi),
    });
    navigationUi = new NavigationUi(wayfinding, {
      edit: EDIT,
      mapFloor: () => state === 'map' ? mapLevel : null,
      onPlacesChanged: updatePlaceControls,
      suspend: () => {
        stopWalking();
        $('touch').hidden = true;
        if (document.pointerLockElement) {
          navigationUnlockPending = true;
          document.exitPointerLock();
        }
      },
      resume: enterPlay,
      dismiss: () => state === 'playing' && enterPlay(),
      onCross: async (leg) => {
        state = 'loading';
        input.reset();
        player.stop();
        $('hud').hidden = true;
        $('touch').hidden = true;
        if (navigationUi.open) navigationUi.dialog.close();
        if (document.pointerLockElement) document.exitPointerLock();
        $('loading').classList.add('crossing');
        setLoading({ name: `Opening ${leg.name}`, text: `From ${leg.instruction}`, fraction: null, ready: false });
        showScreen('loading');
        await handOff(leg.file);
      },
    });
    if (suggestionsRequest) suggestionsRequest.then((items) => navigationUi.editor.setSuggestions(items));
    if (namesRequest) namesRequest.then((items) => navigationUi.editor.setPlaceNames(items));
    if (!EDIT && wayfinding.placed.some((p) => p.connection?.action)) {
      sceneList.then((list) => loadDoorways(wayfinding, list).then((doors) => {
        wayfinding.doors = doors;
        if (doors.length) lastLevel = null;
        addMapAreas(doors, list);
        // A shared link may already have started a walking route to this door.
        if (wayfinding.destination && !wayfinding.transfer) {
          wayfinding.transfer = wayfinding.transferFor(wayfinding.destination);
        }
        if (navigationUi.open && navigationUi.mode === 'search') navigationUi.renderSearch();
      }));
    }
  }
  buildMapTabs();
  setupUi();
  planRequest.then((fit) => {
    navigationUi?.editor?.setPlanChecks([...fit.values()].flatMap(({ checks }) => checks));
    for (const [index, { overlay }] of fit) {
      if (!overlay) continue;
      loadPlanImage(manifest.base, overlay).then((image) => {
        if (!image) return;
        minimap.planImages.set(index, image);
        navigationUi?.editor?.draw();
        if (state === 'map' && mapArea === null && mapLevel === index) {
          updatePlanToggle();
          drawMap();
        }
      });
    }
  });
  player.applyTo(camera);
  startLoop();
  await waitForDisplay();
  if (state === 'error') return;
  state = 'menu';
  const wanted = params.get('poi');
  linkedPlace = wanted ? wayfinding?.placed.find((p) => p.id === wanted) ?? null : null;
  const ready = !wanted ? manifest.venue || 'Ready to explore'
    : linkedPlace ? `Ready. Directions to ${linkedPlace.name} start when you enter.`
      : 'Ready to explore. The linked place is not in this scene.';
  const later = manifest.splats.map((_, i) => i).filter((i) => i !== first)
    .sort((a, b) => Math.abs(a - first) - Math.abs(b - first));
  const startText = later.length && !wanted ? `${manifest.floors[first].name} ready. Loading other floors…` : ready;
  $('loading').classList.remove('crossing');
  setLoading({ name: manifest.name, text: startText, fraction: 1, ready: true });
  if (manifest.venue && !wanted && !entryId && !tour) {
    const origin = wayfinding?.placed.find((p) => p.position.every((x, i) => Math.abs(x - start[i]) < 0.02));
    if (origin && !origin.connection) $('start').textContent = `Start at ${origin.name}`;
  }
  if (DEBUG) exposeDebug();
  // The visitor already chose Enter or Exit at the doorway. A direct link still has a Start screen.
  if (crossing && (!wanted || linkedPlace)) {
    enterPlay(false);
    flashFloor(manifest.name);
    if (!IS_TOUCH) toast(NO_LOCK ? 'Drag to look around.' : 'Drag to look around. Click the view for mouse control.');
  }
  // Avoid competing with the initial download. A jump can request a later floor immediately.
  for (const i of later) {
    if (released || state === 'error') break;
    if (!meshes[i]) await prepareFloor(i).catch(() => { floorLoads[i] = null; }); // retry on demand
  }
  if (state === 'menu' && later.length && !wanted) {
    setLoading({ text: later.every((i) => meshes[i]) ? ready : 'Some floors will retry when you visit them.' });
  }
  if (params.get('preload') !== '0') warmAfter = performance.now() + 1000;
}

/** Links to the other published scenes on the start and pause screens; hidden with only one. */
function showSceneList(list, current) {
  if (list.length < 2) return;
  for (const nav of [$('scene-list'), $('pause-scene-list')]) {
    const label = document.createElement('span');
    label.className = 'muted';
    label.textContent = 'Places';
    nav.replaceChildren(label, ...list.map(({ id, name }) => {
      const link = document.createElement('a');
      link.href = `?scene=${encodeURIComponent(id)}${EDIT ? '&edit=1' : ''}`;
      link.textContent = name;
      if (id === current) link.setAttribute('aria-current', 'page');
      return link;
    }));
    nav.hidden = false;
  }
}

function createRenderer() {
  if (!window.WebGL2RenderingContext) throw new ViewerError('WebGL 2 required', 'This browser does not support WebGL 2. Try the latest Chrome, Edge, Firefox or Safari.');
  try {
    renderer = new THREE.WebGLRenderer({ canvas: $('view'), antialias: false, alpha: false, powerPreference: params.get('power') === 'low' ? 'low-power' : 'high-performance' });
  } catch {
    throw new ViewerError('WebGL 2 unavailable', 'Your browser could not start 3D graphics. Check that hardware acceleration is enabled, then reload.');
  }
  renderer.setClearColor(0x0b0d11, 1);
  renderer.domElement.addEventListener('webglcontextlost', (e) => {
    if (released) return;
    e.preventDefault();
    fatal(new ViewerError('Graphics reset', 'The browser reset the graphics card. Reload the page to continue.'));
  });
  scene = new THREE.Scene();
  camera = new THREE.PerspectiveCamera(FOV, innerWidth / innerHeight, 0.05, 500);
  spark = new SparkRenderer({ renderer }); // antialias stays off: it only costs fill rate for splats
  scene.add(spark);
  window.addEventListener('resize', onResize);
}

async function buildMesh(bytes, file) {
  const m = new SplatMesh({
    fileBytes: bytes,
    fileName: file.name,
    lod: params.get('lod') !== '0',
    // Building a tree can cost more than drawing all the splats on a fast GPU.
    lodAbove: quality === 'high' && !params.has('lod') ? 2_300_000 : 1_000_000,
  });
  await m.initialized;
  if (released) return m.dispose();
  if (!m.numSplats && !m.packedSplats?.lodSplats?.numSplats) throw new Error('Empty splat file');
  m.quaternion.fromArray(manifest.splatQuaternion);
  m.position.fromArray(manifest.splatPosition);
  m.scale.setScalar(manifest.splatScale);
  m.visible = false;
  scene.add(m);
  return m;
}

function prepareFloor(i, progress = () => {}, crossing = false) {
  const file = manifest.splats[i];
  const preview = params.get('preview') !== '0' && file.preview;
  const read = async () => {
    const cached = crossing && await takeModel(file.url);
    if (cached) return { bytes: cached, full: true };
    if (preview) return { bytes: await fetchBytes(preview, `The scene file (${file.name})`, progress), full: false };
    return { bytes: await fetchBytes(file.url, `The scene file (${file.name})`, progress), full: true };
  };
  return floorLoads[i] ??= read().then(async ({ bytes, full }) => {
    if (released) return;
    if (!player) setLoading({ text: 'Preparing the 3D view…', fraction: null });
    let m;
    try {
      m = await buildMesh(bytes, file);
    } catch {
      throw new ViewerError('Could not read the scene', `${file.name} is not a supported splat file.`);
    }
    if (!m) return;
    meshes[i] = m;
    if (!full) upgradeFloor(i, m);
    return m;
  });
}

/** Swap the quick preview for the full model once it has downloaded. The preview stays if this fails. */
async function upgradeFloor(i, small) {
  const file = manifest.splats[i];
  try {
    const big = await buildMesh(await fetchBytes(file.url, `The scene file (${file.name})`, () => {}), file);
    if (!big) return;
    if (released || meshes[i] !== small) return big.dispose();
    meshes[i] = big;
    floorLoads[i] = Promise.resolve(big);
    if (mesh === small) selectFloor(big);
    scene.remove(small);
    small.dispose();
  } catch (e) {
    console.warn('[viewer] full model unavailable, keeping the preview', e);
  }
}

function selectFloor(next) {
  if (mesh) mesh.visible = false;
  mesh = next;
  mesh.visible = true;
}

function showStorey() {
  if (manifest.splats.length < 2 || state !== 'playing') return;
  const li = minimap.playerLevel(player.pos.y);
  if (meshes[li] === mesh) return;
  if (meshes[li]?.numSplats) selectFloor(meshes[li]);
  else waitForFloor(li).catch(fatal);
}

async function waitForFloor(i) {
  state = 'loading';
  input.reset();
  player.stop();
  $('touch').hidden = true;
  setLoading({ text: `Opening ${manifest.floors[i].name}…`, fraction: null, ready: false });
  showScreen('loading');
  selectFloor(await prepareFloor(i));
  await waitForDisplay();
  if (state === 'error') return;
  showScreen(null);
  state = 'playing';
  $('touch').hidden = !IS_TOUCH;
  if (!IS_TOUCH && !input.dragLook && !document.pointerLockElement) pause();
}

/* ------------------------------------------------------------------ quality */

function applyQuality(name) {
  quality = name;
  const p = PRESETS[name];
  renderer.setPixelRatio(pixelRatio(name));
  renderer.setSize(innerWidth, innerHeight, false);
  spark.maxStdDev = p.maxStdDev;
  spark.lodSplatScale = p.lodScale;
  spark.lodRenderScale = p.lodRender;
  stats.reset();
}

function onResize() {
  camera.aspect = innerWidth / innerHeight;
  camera.updateProjectionMatrix();
  renderer.setPixelRatio(pixelRatio(quality));
  renderer.setSize(innerWidth, innerHeight, false);
  if (state === 'map') drawMap();
}

// Auto mode: if the first seconds of play run slow, step the preset down once per window.
let slowSince = 0;
function autoAdapt(now) {
  if (state !== 'playing' || qualityMode !== 'auto') return (slowSince = 0);
  const s = stats.summary(60);
  if (s.frames < 60 || s.avg < 23) return (slowSince = 0);
  slowSince ||= now;
  if (now - slowSince < 3000) return;
  slowSince = 0;
  const i = ORDER.indexOf(quality);
  if (i > 0) {
    applyQuality(ORDER[i - 1]);
  }
}

/* ------------------------------------------------------------------ loop */

let last = 0;
function startLoop() {
  last = performance.now();
  renderer.setAnimationLoop(frame);
  document.addEventListener('visibilitychange', () => {
    if (released || state === 'error' || arActive) return;
    if (document.hidden) renderer.setAnimationLoop(null);
    else {
      last = performance.now();
      stats.reset();
      renderer.setAnimationLoop(frame);
    }
  });
}

function warmNeighbour(now) {
  if (now < warmAfter || !wayfinding?.doors.length) return;
  warmAfter = now + 1000;
  if (wayfinding.destination) return warmDoor(nextDoor(wayfinding), true);
  const idle = () => {
    if (!released && state === 'playing' && !arActive && !navigationUi.open && !wayfinding.destination) {
      warmDoor(nextDoor(wayfinding, params.get('entry')), false);
    }
  };
  if (window.requestIdleCallback) requestIdleCallback(idle, { timeout: 750 });
  else setTimeout(idle, 100);
}

let debugAt = 0;
let tintFrom = null;
function frame(now) {
  const t0 = performance.now();
  const dt = (now - last) / 1000;
  last = now;
  if (state === 'playing' && tour) {
    tourStep(dt);
    updateHud();
  } else if (state === 'playing' && !navigationUi?.open) {
    const before = player.pos;
    let axes = input.axes();
    if (guide) axes = guideAxes(dt, axes);
    player.update(dt, axes);
    if (guide) checkGuide(dt, axes, before);
    freeIfBoxedIn(dt, axes, before);
    updateHud();
    wayfinding?.updateRoute(now, false, Boolean(guide));
    warmNeighbour(now);
    if (guide && !wayfinding?.destination) stopGuide(); // arrived: hand back in the same frame
  }
  player.applyTo(camera);
  if (wayfinding) {
    const active = state === 'playing' && !navigationUi.open;
    wayfinding.setViewActive(active);
    wayfinding.updateView(minimap.playerLevel(player.pos.y), Boolean(document.pointerLockElement));
    const p = player.pos;
    const speed = tintFrom && dt > 0 ? Math.hypot(p.x - tintFrom.x, p.z - tintFrom.z) / dt : 0;
    tintFrom = { x: p.x, z: p.z };
    wayfinding.floorTint.fade(dt, speed, input.showFloor ? 'always' : floorMode, active && !tour);
  }
  showStorey();
  renderer.render(scene, camera);
  wayfinding?.floorTint.render(renderer, camera);
  framesRendered++;
  // intervals over 250 ms are tab switches / stalls, not rendering cost
  if (dt < 0.25) stats.push(dt * 1000, performance.now() - t0);
  autoAdapt(now);
  if (DEBUG && now - debugAt > 250) {
    debugAt = now;
    updateDebug();
  }
}

/* ------------------------------------------------------------------ Guide me */

function startGuide() {
  if (guide || state !== 'playing' || !wayfinding?.destination) return;
  guide = new Guide();
  guideLook = 0;
  guideStuck = 0;
  input.reset();
  $('route-guide').textContent = 'Stop guide';
  $('route-guide').setAttribute('aria-pressed', 'true');
}

function stopGuide(message) {
  if (!guide) return;
  guide = null;
  player.stop();
  $('route-guide').textContent = 'Guide me';
  $('route-guide').setAttribute('aria-pressed', 'false');
  if (message) toast(message);
}

/** This frame's movement while guided: the guide's, until the visitor moves or the route is gone. */
function guideAxes(dt, own) {
  if (Math.abs(own.fwd) + Math.abs(own.right) + Math.abs(own.turn) > 0) {
    stopGuide();
    return own;
  }
  if (!wayfinding.destination) {
    stopGuide();
    return own;
  }
  const idle = { fwd: 0, right: 0, turn: 0, fast: false };
  if (wayfinding.pendingRoute || !wayfinding.route) return idle; // a new route is on its way
  const axes = guide.steer(dt, player, wayfinding.route, wayfinding.placed, wayfinding.destination);
  if (!axes) {
    stopGuide(wayfinding.route.exact ? '' : 'This is as close as the walkable floor goes');
    return idle;
  }
  return axes;
}

/** A guided walker pressing forward without moving for 2 s hands control back. */
function checkGuide(dt, axes, before) {
  const moved = Math.hypot(player.pos.x - before.x, player.pos.z - before.z);
  guideStuck = axes.fwd > 0.5 && moved < 0.002 ? guideStuck + dt : 0;
  if (guideStuck > 2) stopGuide('The guide could not get past here. Walk on yourself.');
}

/** Move along the tour at walking pace, interpolating position and view between path points. */
function tourStep(dt) {
  if (!(dt > 0)) return; // the first frame after a click can carry a negative interval
  const pts = tour.points;
  tourAt = Math.min(tourAt + (TOUR_SPEED * Math.min(dt, 0.1)) / tour.step, pts.length - 1);
  const i = Math.min(Math.floor(tourAt), pts.length - 2);
  if (Math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][2] - pts[i][2]) > 1) {
    // The next take starts elsewhere and nobody filmed the way between: cut to it, not through the walls.
    tourAt = i + 1;
    const p = nav.place(pts[i + 1][0], pts[i + 1][2], pts[i + 1][1] - player.eyeHeight);
    if (p) {
      player.pos = { x: p.x, y: p.y, z: p.z };
      player.eyeY = p.y + player.eyeHeight;
    }
    return;
  }
  const f = tourAt - i;
  const [x, , z, yaw, pitch] = pts[i].map((v, k) => v + (pts[i + 1][k] - v) * f);
  const dx = x - player.pos.x, dz = z - player.pos.z;
  const step = Math.min(1, TOUR_SPEED * Math.min(dt, 0.1) / Math.max(Math.hypot(dx, dz), 1e-6));
  const p = nav.move(player.pos.x, player.pos.y, player.pos.z, dx * step, dz * step);
  player.pos = { x: p.x, y: p.y, z: p.z };
  player.eyeY = p.y + player.eyeHeight;
  player.yaw = yaw;
  player.pitch = pitch;
}

/**
 * A walker who keeps trying to move but cannot go anywhere (a map jump onto a small patch of floor,
 * a gap between furniture) is put back on the nearest point of the filmed path on the same floor.
 * Pressing into one wall does not count: some direction must still be open for that.
 */
function freeIfBoxedIn(dt, axes, before) {
  const trying = Math.abs(axes.fwd) + Math.abs(axes.right) > 0.1;
  const moved = Math.hypot(player.pos.x - before.x, player.pos.z - before.z);
  stuckFor = trying && moved < 0.003 ? stuckFor + dt : 0;
  if (stuckFor < 0.7) return;
  stuckFor = 0;
  const { x, y, z } = player.pos;
  for (let k = 0; k < 16; k++) {
    const m = nav.move(x, y, z, Math.cos(k * Math.PI / 8) * 0.15, Math.sin(k * Math.PI / 8) * 0.15);
    if (Math.hypot(m.x - x, m.z - z) > 0.08) return;
  }
  const floor = minimap.playerLevel(y);
  let best = null, bestD = Infinity;
  for (const [px, eyeY, pz] of walkway) {
    const footY = eyeY - player.eyeHeight;
    if (minimap.playerLevel(footY) !== floor) continue;
    const d = Math.hypot(px - x, pz - z);
    if (d > 0.3 && d < bestD) { bestD = d; best = [px, footY, pz]; }
  }
  const to = best ?? manifest.spawn.position;
  if (player.teleport(...to)) toast('Moved you back to open floor');
}

// Spark may finish decoding a large model before it has selected and sorted any visible splats.
async function waitForDisplay() {
  const start = framesRendered;
  // Spark can briefly expose just the root of its level-of-detail tree.
  const minimum = mesh.packedSplats?.lodSplats ? 2 : 1;
  while (state !== 'error') {
    const frames = framesRendered - start;
    if (frames >= 2 && spark.display.mapping.some((part) => part.node === mesh && part.count >= minimum)) return;
    if (frames > 600) throw new ViewerError('Could not draw the scene', 'The floor did not load. Reload and try again.');
    await new Promise(requestAnimationFrame);
  }
}

function updateHud() {
  if (!minimap) return;
  const li = minimap.drawSmall(player);
  if (li !== lastLevel) {
    const name = minimap.levels[li].name;
    const area = wayfinding?.doors.length ? manifest.name : '';
    $('mini-label').textContent = !area ? name : minimap.levels.length === 1 || area.includes(name)
      ? area : `${area} · ${name}`;
    if (lastLevel !== null && minimap.levels.length > 1) flashFloor(name);
    lastLevel = li;
  }
}

function updateDebug() {
  const s = stats.summary(60);
  const p = player.pos;
  const a = input.axes();
  const surfaces = nav ? nav.surfacesAt(p.x, p.z) : [];
  const surf = nav ? surfaces.map((h) => (h === null ? '-' : h.toFixed(2))).join(' / ') : 'n/a';
  let layer = -1; // the layer whose surface is nearest the feet
  surfaces.forEach((h, i) => {
    if (h !== null && (layer < 0 || Math.abs(h - p.y) < Math.abs(surfaces[layer] - p.y))) layer = i;
  });
  $('debug').textContent =
    `${s.fps.toFixed(0)} fps  ${s.avg.toFixed(1)} ms (p95 ${s.p95.toFixed(1)}, max ${s.max.toFixed(1)})  cpu ${s.cpu.toFixed(1)} ms\n` +
    `pos ${p.x.toFixed(2)} ${p.y.toFixed(2)} ${p.z.toFixed(2)}  yaw ${((player.yaw * 180) / Math.PI).toFixed(0)}°\n` +
    `layer ${layer}  surfaces ${surf}\n` +
    `keys ${[...input.keys].join(' ') || '-'}  forward ${a.fwd}  right ${a.right}  turn ${a.turn}  lock ${document.pointerLockElement ? 'on' : 'off'}${document.fullscreenElement ? '  fullscreen' : ''}\n` +
    `floor ${minimap ? minimap.levels[minimap.playerLevel(p.y)].name : '-'}  state ${state}${meshes.length > 1 ? `  storey splat ${meshes.indexOf(mesh) + 1}` : ''}\n` +
    `quality ${quality} (${qualityMode})  dpr ${renderer.getPixelRatio().toFixed(2)}  ${renderer.domElement.width}x${renderer.domElement.height}\n` +
    `splats ${(mesh?.packedSplats?.numSplats || mesh?.numSplats || 0).toLocaleString('en')}  active ${spark.activeSplats?.toLocaleString?.('en') ?? '?'}`;
}

/* ------------------------------------------------------------------ states */

/**
 * Resolves true once the view holds the mouse. Some browsers return no promise and report only through
 * pointerlockchange or pointerlockerror; Chrome also refuses a request made within about a second of Escape.
 */
function lockOnce(el, options) {
  return new Promise((resolve) => {
    const done = (ok) => {
      clearTimeout(timer);
      document.removeEventListener('pointerlockchange', change);
      document.removeEventListener('pointerlockerror', fail);
      resolve(ok);
    };
    const change = () => document.pointerLockElement === el && done(true);
    const fail = () => done(false);
    const timer = setTimeout(() => done(document.pointerLockElement === el), 1500);
    document.addEventListener('pointerlockchange', change);
    document.addEventListener('pointerlockerror', fail);
    try {
      el.requestPointerLock(options)?.catch?.(fail);
    } catch {
      fail();
    }
  });
}

async function requestLock() {
  const el = renderer.domElement;
  if (await lockOnce(el, { unadjustedMovement: true }) || document.pointerLockElement === el) return true;
  // Raw input may be unsupported. Let the refusal's error event pass before the plain request.
  await new Promise((resolve) => setTimeout(resolve, 30));
  return lockOnce(el);
}

async function enterPlay(captureMouse = true) {
  input.reset();
  player.stop();
  state = 'playing';
  showScreen(null);
  $('hud').hidden = false;
  $('touch').hidden = !IS_TOUCH;
  last = performance.now();
  if (linkedPlace) {
    wayfinding.directions(linkedPlace);
    linkedPlace = null;
  }
  if (IS_TOUCH) return;
  const view = renderer.domElement;
  view.focus({ preventScroll: true });
  if (document.pointerLockElement === view) return;
  // Mouse capture can fail after Escape or in an embedded viewer. Keep walking enabled.
  input.dragLook = true;
  if (NO_LOCK || !captureMouse) return;
  const ok = await requestLock();
  if (!ok && state === 'playing' && !document.pointerLockElement && !navigationUi?.open) {
    toast('Use WASD to move. Drag with the left button to look around.', 5000);
  }
}

/* ------------------------------------------------------------------ AR directions */

/** QR code for this scene, to open on an Android phone and walk there with AR. */
async function togglePhoneQr() {
  const figure = $('ar-qr');
  if (figure.hidden) {
    const url = new URL(location.href);
    url.search = url.hash = '';
    url.searchParams.set('scene', manifest.id);
    try {
      const { renderSVG } = await import('uqr');
      figure.querySelector('img').src = `data:image/svg+xml,${encodeURIComponent(renderSVG(url.href, { border: 4, ecc: 'M' }))}`;
    } catch {
      return toast('Could not show a QR code.');
    }
  }
  figure.hidden = !figure.hidden;
  $('ar-phone').setAttribute('aria-expanded', String(!figure.hidden));
}

function startAr() {
  const destination = wayfinding?.destination;
  if (arActive || state !== 'playing' || !destination?.position || wayfinding.pendingRoute) return;
  arNavigation ??= new ArNavigation({ wayfinding, onEnd: endAr });
  stopGuide();
  arActive = true;
  input.reset();
  player.stop();
  renderer.setAnimationLoop(null);
  // Called inside the tap: the browser opens AR only during the user's gesture.
  arNavigation.start(destination).catch((error) => {
    console.warn('AR did not start:', error);
    toast(error.name === 'NotAllowedError'
      ? 'Allow camera and AR access in Chrome, then try again.'
      : 'AR could not start. Check Chrome and Google Play Services for AR.');
    endAr(null);
  });
}

/** Back from AR: the 3D view resumes where the phone was, when AR knew it. */
function endAr(position) {
  if (!arActive) return;
  arActive = false;
  if (position) player.teleport(...position);
  last = performance.now();
  stats.reset();
  renderer.setAnimationLoop(frame);
}

/** Drop held keys and the guide, so the walker cannot keep moving without input. */
function stopWalking() {
  input?.reset();
  stopGuide();
  player?.stop();
}

function pause() {
  if (state !== 'playing' || navigationUi?.open) return;
  state = 'paused';
  stopWalking();
  $('touch').hidden = true;
  showScreen('pause');
  if (document.pointerLockElement) document.exitPointerLock();
}

function openMap() {
  if (state !== 'playing' || !minimap) return;
  state = 'map';
  stopWalking();
  $('touch').hidden = true;
  if (document.pointerLockElement) document.exitPointerLock();
  showScreen('map');
  showMapArea(null);
}

/** The big map's current area: this one (with the walker) or one behind a door. */
const activeMap = () => mapArea === null ? minimap : mapAreas[mapArea].map;

function drawMap() {
  activeMap().drawBig(mapArea === null ? player : null, mapLevel);
}

function showMapArea(i) {
  mapArea = i;
  const map = activeMap();
  mapLevel = i === null ? minimap.playerLevel(player.pos.y) : map.currentLevel(mapAreas[i].door.from.y);
  renderMapTabs();
  map.resetZoom();
  drawMap();
}

/** One map tab per area behind a door, so the whole venue's places can be seen and chosen. */
function addMapAreas(doors, scenes) {
  for (const door of doors) {
    const id = door.via.connection.scene;
    const name = scenes.find((s) => s.id === id)?.name;
    if (!name || mapAreas.some((a) => a.id === id)) continue;
    const map = new Minimap(door.nav, door.floors, { big: $('map-canvas') });
    map.pick = () => null; // waypoints only exist where the walker is
    map.labels = minimap.labels;
    map.showPlan = minimap.showPlan;
    map.setPois(door.goals);
    const link = doorLink(manifest.surfaces, door.via, door.surfaces, door.entrance);
    const area = { id, name, door, map, link };
    mapAreas.push(area);
    loadManifest(id).then(async (next) => {
      for (const [index, { overlay }] of await loadPlanFit(next)) {
        const image = overlay && await loadPlanImage(next.base, overlay);
        if (!image) continue;
        map.planImages.set(index, image);
        if (state === 'map' && (activeMap() === map || venueMap)) {
          updatePlanToggle();
          drawMap();
        }
      }
    }).catch(() => {}); // the plan is optional; pins and walkable floor still show
  }
  joinVenue();
  if (state === 'map') renderMapTabs();
}

/** One map for the whole venue: each area behind a door drawn where its door says it is. */
function joinVenue() {
  venueMap = mapAreas.length > 0 && mapAreas.every((a) => a.link);
  if (!venueMap) return;
  const joined = mapAreas.map((a) => ({
    map: a.map, link: a.link, area: a, level: a.door.via.floor, farLevel: a.map.currentLevel(a.door.from.y),
  }));
  minimap.join(joined);
  // Every area turns the venue the same way: as the area with the most floor would.
  const size = (m) => m.levels.reduce((n, _, i) => n + m.level(i).cells.length, 0);
  const anchor = joined.reduce((best, j) => (size(j.map) > size(best?.map ?? minimap) ? j : best), null);
  if (anchor) {
    const back = { map: minimap, link: invertLink(anchor.link), level: anchor.farLevel, farLevel: anchor.level };
    minimap.axis = anchor.map.axisWith([back]) + Math.atan2(anchor.link.sin, anchor.link.cos);
  }
}

/** Directions to a place in another area: walk to its door, cross, then continue there. */
function directionsThrough(area, poi) {
  const leg = wayfinding.transferFor(area.door.via, poi);
  if (!leg) return toast('The connecting door is unavailable.');
  closeMap(true);
  wayfinding.directions(area.door.via, performance.now(), leg);
}

function closeMap(resume) {
  if (state !== 'map') return;
  if (resume) enterPlay();
  else {
    state = 'playing';
    pause();
  }
}

function buildMapTabs() {
  const tabs = $('map-tabs');
  tabs.addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (!b) return;
    mapLevel = Number(b.dataset.i);
    renderMapTabs();
    drawMap();
  });
  $('map-areas').addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (b) showMapArea(b.dataset.area === '' ? null : Number(b.dataset.area));
  });
  $('map-plan').addEventListener('change', (e) => {
    for (const map of [minimap, ...mapAreas.map((a) => a.map)]) map.showPlan = e.target.checked;
    activeMap().resetZoom();
    drawMap();
  });
}

function updatePlanToggle() {
  $('map-plan-toggle').hidden = !activeMap().planImages.has(mapLevel) &&
    !(venueMap && minimap.joined.some((j) => j.level === mapLevel && j.map.planImages.size));
  $('map-plan').checked = activeMap().showPlan;
}

function renderMapTabs() {
  updatePlanToggle();
  const map = activeMap();
  const categories = new Set(map.bigPois(mapLevel).map((p) => p.category));
  const legend = $('map').querySelector('.legend');
  legend.hidden = !categories.size;
  for (const item of legend.children) item.hidden = !categories.has(item.dataset.category);
  const help = [];
  if (mapArea !== null) help.push(`Select a place for directions through ${mapAreas[mapArea].door.via.name}.`);
  else {
    if (wayfinding) help.push('Choose open floor for a waypoint.');
    if (categories.size) help.push('Select a name or pin for details.');
    if (venueMap) help.push(`Select a place in ${mapAreas.map((a) => a.name).join(' or ')} for directions.`);
  }
  help.push(IS_TOUCH ? 'Pinch to zoom. Drag to pan.' : 'Scroll to zoom. Drag to pan.');
  $('map-help').textContent = help.join(' ');
  const areas = $('map-areas');
  areas.hidden = !mapAreas.length || venueMap;
  if (!areas.hidden) {
    areas.replaceChildren(...[{ name: manifest.name }, ...mapAreas].map((a, k) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.role = 'tab';
      b.dataset.area = k ? String(k - 1) : '';
      b.setAttribute('aria-selected', String((k ? k - 1 : null) === mapArea));
      b.textContent = a.name;
      return b;
    }));
  }
  $('map-tabs').hidden = map.levels.length < 2;
  if (map.levels.length < 2) return;
  const buttons = map.levels.map((l, i) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.role = 'tab';
    b.dataset.i = String(i);
    b.setAttribute('aria-selected', String(i === mapLevel));
    b.textContent = l.name;
    return b;
  });
  $('map-tabs').replaceChildren(...buttons);
}

function updatePlaceControls() {
  const places = wayfinding?.placed ?? [];
  for (const id of ['open-search', 'pause-search', 'wayfinding-hint', 'wayfinding-hint-e', 'wayfinding-start-hint', 'touch-search-hint']) {
    $(id).hidden = !places.length;
  }
  $('opt-labels').closest('label').hidden = !places.length && !wayfinding?.pins.length;
  const arPlaces = places.some((a) => places.some((b) => alignmentPair(a, b)));
  $('route-ar-hint').hidden = $('route-ar').hidden = !canOpenAr || !arPlaces;
  // A computer cannot run AR: offer the same page on a phone, when the phone can reach this address.
  $('ar-phone').hidden = canOpenAr || IS_TOUCH || !arPlaces || !canShareQr(location);
  if (state === 'map') renderMapTabs();
}

function setupUi() {
  updatePlaceControls();
  if (wayfinding) {
    $('doorway').addEventListener('click', () => {
      if (state === 'playing' && !arActive && !navigationUi.open) navigationUi.crossDoor();
    });
    $('route-ar').addEventListener('click', startAr);
    $('ar-phone').addEventListener('click', togglePhoneQr);
    $('route-guide').addEventListener('click', () => (guide ? stopGuide() : startGuide()));
    arSupported().then((ok) => { canOpenAr = ok; updatePlaceControls(); });
  }
  $('start').addEventListener('click', () => state === 'menu' && enterPlay());
  $('resume').addEventListener('click', () => state === 'paused' && enterPlay());
  // Left click captures the mouse; a drag-look that ends on the view is not a click.
  // Right click releases it and keeps walking. Esc still opens the menu.
  const view = renderer.domElement;
  let downAt = null;
  view.addEventListener('mousedown', (e) => {
    if (e.button === 0) downAt = { x: e.clientX, y: e.clientY };
    if (e.button !== 2 || state !== 'playing' || document.pointerLockElement !== view) return;
    input.dragLook = true; // the unlock below then does not pause
    document.exitPointerLock();
    toast('Mouse released. Click the view to capture it again.');
  });
  view.addEventListener('contextmenu', (e) => e.preventDefault());
  view.addEventListener('click', (e) => {
    if (state !== 'playing' || navigationUi?.open) return;
    const dragged = downAt && Math.hypot(e.clientX - downAt.x, e.clientY - downAt.y) > 5;
    downAt = null;
    if (document.pointerLockElement === view && wayfinding?.aimed) {
      navigationUi.openInfo(wayfinding.aimed);
    } else if (!NO_LOCK && input.dragLook && !dragged) {
      requestLock().then((ok) => {
        if (!ok && state === 'playing' && !navigationUi?.open) toast('Click the view again to capture the mouse. Drag to look meanwhile.');
      });
    }
  });

  const sens = $('sens');
  sens.value = String(sensitivity);
  const showSens = () => ($('sens-out').textContent = `${Number(sens.value).toFixed(1)}×`);
  showSens();
  sens.addEventListener('input', () => {
    sensitivity = Number(sens.value);
    showSens();
    saveSettings({ sensitivity });
  });

  // Graphics: Auto keeps stepping down on slow frames; a named preset is held.
  const qualityPick = $('quality-pick');
  const showQuality = () => {
    for (const b of qualityPick.querySelectorAll('button')) b.setAttribute('aria-checked', String(b.dataset.q === qualityMode));
  };
  showQuality();
  qualityPick.addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (!b) return;
    qualityMode = b.dataset.q;
    applyQuality(qualityMode === 'auto' ? detectPreset(renderer.getContext()) : qualityMode);
    saveSettings({ quality: qualityMode });
    showQuality();
  });

  // Place names on the walls and the maps, and the corner map itself.
  const labels = $('opt-labels');
  const mini = $('opt-mini');
  const floorPick = $('floor-pick');
  const hint = $('opt-hint');
  const showOptions = () => {
    document.body.classList.toggle('no-labels', !labels.checked);
    document.body.classList.toggle('no-mini', !mini.checked);
    document.body.classList.toggle('no-hint', !hint.checked);
    minimap.labels = labels.checked;
    for (const { map } of mapAreas) map.labels = labels.checked;
    minimap.lastKey = '';
    for (const b of floorPick.querySelectorAll('button')) b.setAttribute('aria-checked', String(b.dataset.mode === floorMode));
  };
  labels.checked = settings.labels ?? true;
  mini.checked = settings.mini ?? true;
  floorMode = FLOOR_MODES.includes(settings.floorMode) ? settings.floorMode
    : settings.floor === false || !manifest.showWalkway ? 'off' : 'moving';
  hint.checked = settings.hint ?? true;
  showOptions();
  labels.addEventListener('change', () => (showOptions(), saveSettings({ labels: labels.checked })));
  mini.addEventListener('change', () => (showOptions(), saveSettings({ mini: mini.checked })));
  const setFloor = (mode) => {
    floorMode = mode;
    showOptions();
    saveSettings({ floorMode });
  };
  floorPick.addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (b) setFloor(b.dataset.mode);
  });
  cycleFloor = () => {
    setFloor(FLOOR_MODES[(FLOOR_MODES.indexOf(floorMode) + 1) % FLOOR_MODES.length]);
    toast(FLOOR_TOASTS[floorMode], 2200);
  };
  hint.addEventListener('change', () => (showOptions(), saveSettings({ hint: hint.checked })));
  const voice = $('opt-voice');
  voice.checked = settings.voice ?? true;
  setVoice(voice.checked);
  voice.addEventListener('change', () => (setVoice(voice.checked), saveSettings({ voice: voice.checked })));
  voice.closest('label').hidden = !voiceAvailable || !wayfinding;
  floorPick.closest('.setting').hidden = $('floor-hint').hidden = $('floor-start-hint').hidden = !wayfinding;
  $('opt-hint').closest('label').hidden = IS_TOUCH;
  // Switching windows or tabs keeps play going: nothing may walk on alone, and a click recaptures the mouse.
  window.addEventListener('blur', () => {
    blurAt = performance.now();
    stopWalking();
  });
  document.addEventListener('visibilitychange', () => document.hidden && stopWalking());
  window.addEventListener('contextmenu', (e) => e.defaultPrevented || stopWalking());
  document.addEventListener('pointerlockchange', () => {
    if (document.pointerLockElement) {
      if (navigationUi?.open) {
        navigationUnlockPending = true;
        document.exitPointerLock();
      } else {
        // The browser can deliver the unlock event after a fast relock.
        navigationUnlockPending = false;
        input.dragLook = false;
      }
      return;
    }
    if (navigationUnlockPending) {
      navigationUnlockPending = false;
      return;
    }
    if (state !== 'playing' || navigationUi?.open) return;
    stopWalking();
    if (input.dragLook) return; // a right click released the mouse
    // Chrome keeps the Escape that ends mouse capture to itself. An unlock while the page keeps focus is that
    // Escape and opens the menu; one caused by switching windows or tabs is not.
    input.dragLook = true;
    const lostAt = unlockedAt = performance.now();
    setTimeout(() => {
      if (state === 'playing' && !document.pointerLockElement && document.hasFocus() && blurAt < lostAt - 250) pause();
    }, 150);
  });
  document.addEventListener('keydown', (e) => {
    if (e.repeat || e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || navigationUi?.open) return;
    if (e.code === 'Escape') {
      if (state === 'paused') {
        e.preventDefault();
        // Chrome may still deliver the Escape that released the mouse, after the unlock has paused.
        if (performance.now() - unlockedAt < 300) return;
        // Escape is not a user gesture, so the browser refuses mouse capture here. Walk and drag-look until a click.
        enterPlay(false);
        if (!IS_TOUCH) toast(NO_LOCK ? 'Drag to look around.' : 'Drag to look around. Click the view to capture the mouse.');
      } else if (state === 'map' || (state === 'playing' && (input.dragLook || IS_TOUCH))) {
        e.preventDefault();
        if (state === 'map') closeMap(false);
        else pause();
      }
      return;
    }
    if (e.target instanceof HTMLElement && e.target.matches('input, textarea, select, [contenteditable]')) return;
    const canOpenNavigation = navigationUi && (state === 'playing' || state === 'paused' || state === 'map');
    if (canOpenNavigation && wayfinding.placed.length && e.key === '/') {
      e.preventDefault();
      navigationUi.openSearch();
    } else if (state === 'playing' && e.code === 'KeyX' && wayfinding?.clear()) {
      e.preventDefault();
    } else if (state === 'playing' && !arActive && navigationUi && e.code === 'KeyE' && !$('doorway').hidden) {
      // E crosses at a door prompt; anywhere else it opens the aimed place.
      e.preventDefault();
      navigationUi.crossDoor();
    } else if (state === 'playing' && e.code === 'KeyV' && wayfinding) {
      e.preventDefault();
      cycleFloor();
    } else if (state === 'playing' && e.code === 'KeyG' && wayfinding?.destination) {
      e.preventDefault();
      if (guide) stopGuide();
      else startGuide();
    } else if (canOpenNavigation && EDIT && e.code === 'KeyT') {
      e.preventDefault();
      navigationUi.editor.open();
    } else if (state === 'playing' && e.code === 'KeyE' && document.pointerLockElement && wayfinding?.aimed) {
      navigationUi.openInfo(wayfinding.aimed);
    } else if (e.code === 'KeyM') {
      if (state === 'playing') openMap();
      else if (state === 'map') closeMap(true);
    }
  });

  bindMapInput(activeMap, drawMap, (e) => {
    if (!wayfinding || state !== 'map') return;
    if (mapArea !== null) {
      const poi = activeMap().pickPoi(e);
      if (poi) directionsThrough(mapAreas[mapArea], poi);
      return;
    }
    const poi = minimap.pickPoi(e);
    if (poi?.area) return directionsThrough(poi.area, poi.source);
    if (poi) return navigationUi.openInfo(poi);
    const hit = minimap.pick(e);
    if (!hit) return;
    wayfinding.directions({ name: 'Map waypoint', floor: mapLevel, position: [hit.x, hit.y, hit.z] });
  });
  if (navigationUi) {
    const small = $('mini-canvas');
    small.classList.add('wayfinding-map');
    small.addEventListener('click', (e) => {
      if (state !== 'playing') return;
      const poi = minimap.pickPoi(e, true);
      if (poi) navigationUi.openInfo(poi);
    });
    small.addEventListener('mousemove', (e) => small.classList.toggle('pick', Boolean(minimap.pickPoi(e, true))));
  }
  // clicking the dim backdrop (not the map or tabs) closes the map
  $('map').addEventListener('click', (e) => e.target === $('map') && closeMap(true));

  $('map-close').addEventListener('click', () => closeMap(true));

  if (IS_TOUCH) {
    input.enableTouch($('touch-left'), $('touch-right'), $('stick'), $('knob'));
    $('touch-menu').addEventListener('click', () => pause());
    $('touch-map').addEventListener('click', () => openMap());
    $('hint').hidden = true;
  }
}

/* ------------------------------------------------------------------ debug hooks */

function exposeDebug() {
  $('debug').hidden = false;
  window.__viewer = {
    Spark, THREE, renderer, camera, scene, spark, meshes, player, nav, minimap, input, stats, manifest, wayfinding,
    get editorMap() { return navigationUi?.editor?.map; },
    get mesh() { return mesh; },
    get mapAreas() { return mapAreas; },
    gpu: describeGpu(renderer.getContext()),
    get state() { return state; },
    get quality() { return quality; },
    get floorMode() { return floorMode; },
    applyQuality,
    setLook(yaw, pitch = 0) { player.yaw = yaw; player.pitch = pitch; },
  };
}
