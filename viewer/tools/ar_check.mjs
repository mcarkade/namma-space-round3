// AR directions flow in real Chrome, with the phone's tracking simulated: no WebXR session is opened.
// The phone space is the model turned and shifted by a known amount; the check marks two places, walks,
// realigns and arrives, and compares the drawn chevrons and cues with the model.
//   node tools/ar_check.mjs [baseUrl] [--headless] [--software]   (dev server running; test-house fixture)
import { chromium } from 'playwright';

const base = (process.argv.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:5173/').replace(/\/?$/, '/');
const software = process.argv.includes('--software') ? ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] : [];
const browser = await chromium.launch({ channel: 'chrome', args: ['--mute-audio', ...software], headless: process.argv.includes('--headless') });
const page = await browser.newPage({ viewport: { width: 412, height: 915 } });
const errors = [];
page.on('pageerror', (e) => errors.push(e.message));
page.on('console', (m) => m.type() === 'error' && !/X4122|X3203|X3550|\[vite\]|Program Info Log|ReadPixels/.test(m.text()) && errors.push(m.text()));
await page.goto(`${base}?scene=test-house&debug=1`);
await page.waitForFunction(() => window.__viewer?.state === 'menu', null, { timeout: 60000 });
await page.click('#start');

const results = await page.evaluate(async () => {
  const { ArNavigation } = await import('/src/ar.js');
  const { toPhone, toModel } = await import('/src/ar-math.js');
  const { THREE, wayfinding } = window.__viewer;
  const $ = (id) => document.getElementById(id);
  const out = {};
  const truth = { yaw: 0.9, t: [1.5, -0.2, -3] };
  const place = (id) => wayfinding.placed.find((p) => p.id === id);
  const ar = new ArNavigation({ wayfinding, onEnd: () => {} });
  window.showRealign = () => {
    ar.overlay.hidden = false;
    ar.setPhase('realign');
    ar.hit = null;
    ar.markReady();
  };
  ar.renderer = ar.createRenderer();
  Object.assign(ar, {
    session: { end() {} }, destination: place('reading-room'), heights: [], T: null, route: null,
    lastPos: null, startGuess: [2.5, 0, 2], // the fixture's spawn, next to the entrance
  });
  ar.places = wayfinding.placed;
  ar.setPhase('here');
  const chosen = () => ar.selected?.id;
  out.suggestHere = { place: chosen(), button: $('ar-mark').textContent };
  // Aim the ring at a place's floor (the phone stands over the spot, as when looking down at your feet).
  const markAt = (id, phone) => {
    if (id) ar.selected = place(id);
    ar.hit = phone;
    ar.viewer = [phone[0], phone[1] + 1.4, phone[2]];
    ar.viewerY = phone[1] + 1.4;
    ar.mark();
  };
  // "I'm here" with no floor seen yet: the floor is taken straight below the phone.
  const standHere = (model) => {
    ar.hit = null;
    ar.viewer = toPhone(truth, [model[0], model[1] + 1.4, model[2]]);
    ar.viewerY = ar.viewer[1];
    ar.mark();
  };
  let clock = performance.now();
  const standAt = async (model) => {
    ar.viewer = toPhone(truth, [model[0], model[1] + 1.4, model[2]]);
    ar.lost = false;
    for (let i = 0; i < 60; i++) {
      clock += 2000;
      ar.guide(clock);
      await new Promise((r) => setTimeout(r, 30));
      if (ar.route && !ar.planning) break;
    }
    ar.guide(clock);
  };

  // A wrong second place is refused (8.2 m in the model, marked 5 m away).
  markAt('entrance', toPhone(truth, place('entrance').position));
  $('ar-place').click();
  const names = [...$('ar-list').querySelectorAll('strong')].map(el => el.textContent);
  const gallery = [...$('ar-list').children].find(el => el.querySelector('strong').textContent === 'East Gallery');
  gallery.click();
  out.picker = { names, selected: chosen(), closed: $('ar-picker').hidden && !$('ar-card').hidden };
  markAt(null, toPhone(truth, [7.5, 0, 0.95]));
  out.refused = { phase: ar.phase, text: $('ar-step').textContent, marks: ar.marks.length, start: ar.marks[0]?.place.id };
  $('ar-restart').click();

  // Two good marks: "I'm here" at the suggested entrance, then the suggested second place, 5 cm off.
  ar.selected = place('entrance');
  standHere(place('entrance').position);
  out.suggestPoint = { place: chosen(), text: $('ar-step').textContent, label: $('ar-place-label').textContent };
  const g = place(chosen()).position;
  markAt(null, toPhone(truth, [g[0] + 0.05, g[1], g[2]]));
  out.aligned = { phase: ar.phase, yawError: Math.abs(ar.T.yaw - truth.yaw), text: $('ar-step').textContent };

  await standAt([3.0, 0, 1.5]);
  const original = { transform: ar.T, route: ar.route, heights: ar.heights.length, viewer: ar.viewer };
  const checkAt = (dx, dy, dz) => {
    const [x, y, z] = place('welcome-room').position;
    ar.selected = place('welcome-room');
    ar.hit = toPhone(original.transform, [x + dx, y + dy, z + dz]);
    ar.markReady();
    $('ar-mark').click();
    return $('ar-result').hidden ? $('ar-step').textContent : $('ar-result').textContent;
  };
  const offer = !ar.checkButton.hidden;
  ar.checkButton.click();
  const excluded = ['entrance', 'pillar', 'reading-room'].every((id) => !ar.choices.includes(place(id)));
  const checking = ar.phase === 'check' && !ar.routeGroup.visible && !ar.checkButton.hidden;
  ar.checkButton.click();
  out.skip = { offer, excluded, checking, back: ar.phase === 'guide' && ar.routeGroup.visible };
  ar.guide(clock);
  ar.checkButton.click();
  const wrongLevel = checkAt(0, 3, 0);
  const small = checkAt(0.18, 0.02, 0.24);
  ar.guide(clock);
  ar.checkButton.click();
  const large = checkAt(0.42, 0, -0.56);
  out.offset = { wrongLevel, small, large, unchanged: ar.T === original.transform && ar.route === original.route &&
    ar.heights.length === original.heights && ar.viewer === original.viewer && ar.phase === 'guide' };
  ar.pauseTracking();
  out.kept = { result: !$('ar-result').hidden && $('ar-result').textContent === large, lost: $('ar-lost').textContent };
  ar.lost = false;
  ar.updateVisibility();
  out.kept.after = !$('ar-result').hidden && $('ar-result').textContent === large;
  ar.guide(clock);
  ar.routeGroup.updateMatrixWorld(true);
  const shown = ar.chevrons.filter((c) => c.visible);
  // Each chevron, carried into phone space by the group, must sit where the model point maps.
  const worst = Math.max(...shown.map((c) => {
    const w = c.getWorldPosition(new THREE.Vector3());
    const want = toPhone(ar.T, [c.position.x, c.position.y, c.position.z]);
    return Math.hypot(w.x - want[0], w.y - want[1], w.z - want[2]);
  }));
  const first = shown[0]?.position;
  out.start = {
    chevrons: shown.length, worst, floor: $('ar-floor').textContent, cue: $('ar-cue').textContent, detail: $('ar-detail').textContent,
    firstOnRoute: first ? Math.min(...ar.route.points.map((p) => Math.hypot(p[0] - first.x, p[2] - first.z))) : null,
    routeEnd: ar.route.points.at(-1),
  };

  // three's window loop also calls frame() without an XR frame once the session runs: that must not read as lost.
  ar.lost = false;
  ar.frame(0, undefined);
  out.windowLoop = { lost: ar.lost };

  // The hint points out the route when it is out of view. Phone level and facing -Z, or looking down with the
  // top edge toward -Z.
  const yaw0 = { x: 0, y: 0, z: 0, w: 1 };
  const down = { x: Math.sin(-0.7), y: 0, z: 0, w: Math.cos(-0.7) };
  const lookAt = (q, [dx, dz]) => {
    ar.orientation = q;
    ar.showLook(toModel(ar.T, [ar.viewer[0] + dx, ar.viewer[1], ar.viewer[2] + dz]));
    return $('ar-look').hidden ? '' : $('ar-look').textContent;
  };
  out.look = {
    ahead: lookAt(yaw0, [0, -2]), behind: lookAt(yaw0, [0, 2]), left: lookAt(yaw0, [-2, 0]),
    right: lookAt(yaw0, [2, 0]), downAhead: lookAt(down, [0, -2]),
  };
  // A leftward path followed by a right turn should give one instruction at a time.
  const [phoneX, phoneY, phoneZ] = ar.viewer;
  const at = (dx, dz) => toModel(ar.T, [phoneX + dx, phoneY - 1.4, phoneZ + dz]);
  ar.route = { points: [at(0, 0), at(-3, 0), at(-3, -3)] };
  ar.along = [0, 3, 6];
  ar.orientation = yaw0;
  ar.guide(clock);
  out.faceFirst = { look: $('ar-look').textContent, cue: $('ar-cue').textContent };
  ar.orientation = { x: 0, y: Math.SQRT1_2, z: 0, w: Math.SQRT1_2 };
  ar.guide(clock);
  out.faceFirst.after = $('ar-cue').textContent;
  ar.orientation = null;

  // Drift into a wall cell (beside the stairs): the route starts from the nearest floor the body fits.
  ar.route = null;
  await standAt([5.57, 0, 3.8]);
  out.wall = { points: ar.route?.points.length ?? 0, detail: $('ar-detail').textContent, start: ar.lastPos };

  await standAt(place('stair-entrance').position);
  out.stairs = { cue: $('ar-cue').textContent };

  // Drift: the phone thinks it is 0.5 m off. Realign at the place it suggests near the stairs.
  ar.setPhase('realign');
  out.suggestRealign = { place: chosen(), title: $('ar-title').textContent };
  const paused = $('ar-route').hidden && !ar.routeGroup.visible && ar.checkButton.textContent === 'Back';
  ar.checkButton.click();
  out.cancelRealign = paused && ar.phase === 'guide' && ar.routeGroup.visible && ar.T === original.transform;
  $('ar-realign').click();
  const c = place(chosen()).position;
  const corrected = place(chosen());
  markAt(null, toPhone(truth, [c[0] + 0.5, c[1], c[2]]));
  out.realign = { phase: ar.phase, text: $('ar-step').textContent, before: $('ar-result').textContent, shift: Math.hypot(...toModel(ar.T, [0, 0, 0]).map((v, i) => v - toModel(truth, [0, 0, 0])[i])) };
  await standAt(place('stair-entrance').position);
  out.excludesCorrection = !ar.canCheck(corrected);

  ar.T = { ...truth };
  ar.setTransform();
  await standAt(place('reading-room').position);
  out.arrived = { detail: $('ar-detail').textContent, floor: $('ar-floor').textContent, chevrons: ar.chevrons.filter((x) => x.visible).length };
  wayfinding.transfer = { instruction: 'Take East lift to Ground floor.' };
  ar.guide(clock);
  out.transfer = { detail: $('ar-detail').textContent, cue: $('ar-cue').textContent };
  wayfinding.transfer = { doorway: true, instruction: 'Side door' };
  ar.guide(clock);
  out.doorOnly = { detail: $('ar-detail').textContent, cue: $('ar-cue').textContent };
  wayfinding.transfer = { doorway: true, instruction: 'Side door', goal: { id: 'stage', name: 'Stage' } };
  ar.guide(clock);
  out.door = { detail: $('ar-detail').textContent, cue: $('ar-cue').textContent };
  wayfinding.transfer = null;
  // Standing directly below the goal can still project onto the very end of the old path.
  const [x, , z] = place('reading-room').position;
  ar.viewer = toPhone(truth, [x, 1.4, z]);
  ar.guide(clock + 2000);
  out.below = { detail: $('ar-detail').textContent, floor: $('ar-floor').textContent };
  await standAt([x, 0, z]);
  out.replanned = { detail: $('ar-detail').textContent, chevrons: ar.chevrons.some((c) => c.visible) };

  // A tracked camera and a floor hit are independent. Exercise the frame callbacks
  // and actual buttons, including a pause between the two marks.
  ar.overlay.hidden = false;
  ar.startGuess = place('entrance').position;
  ar.T = null;
  ar.startFloor = 0;
  ar.viewer = ar.lastPos = null;
  ar.lost = true;
  ar.hitSource = {};
  ar.setPhase('here');
  const mark = $('ar-mark');
  const frame = (tracking, point, up = 1) => {
    const [x, y, z] = point ?? [0, 0, 0];
    const matrix = new THREE.Matrix4().makeTranslation(x, y, z).elements;
    matrix[5] = up;
    ar.frame(clock += 100, {
      getViewerPose: () => tracking === 'lost' ? null : {
        emulatedPosition: tracking === 'emulated',
        transform: { position: { x, y: 1.4, z: z + 0.2 }, orientation: yaw0 },
      },
      getHitTestResults: () => point ? [{ getPose: () => ({ transform: { matrix } }) }] : [],
    });
  };
  const second = place('pillar').position;
  const starting = mark.disabled && !mark.hidden;
  frame('ok', [0, 0.8, 0]);
  const startTableRejected = !ar.hit && !ar.reticle.visible;
  frame('ok', ar.startGuess);
  mark.click();
  const fresh = ar.phase === 'point' && mark.disabled && !ar.hit && !ar.reticle.visible;
  frame('lost');
  const pause = !mark.hidden && mark.disabled && mark.textContent === 'Mark' && $('ar-title').offsetHeight > 0 &&
    /paused/i.test($('ar-lost').innerText) && /side to side/i.test($('ar-lost').innerText) &&
    /start is kept/.test($('ar-lost').innerText) && /Mark returns when tracking resumes/.test($('ar-target').innerText);
  ar.lostAt -= 9000;
  frame('lost');
  const stillPaused = /Still paused.*start is kept/.test($('ar-lost').innerText) && mark.disabled;
  frame('emulated', second);
  mark.click();
  const blocked = ar.marks.length === 1 && mark.disabled && !ar.reticle.visible;
  frame('ok');
  const scan = mark.disabled && mark.textContent === 'Mark' && /level floor/i.test($('ar-target').innerText);
  // A ring near the start is not yet the second place: Mark stays off and says how far to go.
  frame('ok', [ar.startGuess[0] + 1, ar.startGuess[1], ar.startGuess[2]]);
  const early = mark.disabled && ar.reticle.visible && /Ring too close/.test($('ar-target').innerText);
  frame('ok', second, 0);
  const wallRejected = mark.disabled && !ar.reticle.visible;
  frame('ok', [second[0], second[1] + 0.8, second[2]]);
  const tableRejected = mark.disabled && !ar.reticle.visible;
  frame('ok', second);
  ar.session.visibilityState = 'visible-blurred';
  frame('ok', second);
  const interrupted = mark.disabled && !ar.reticle.visible;
  ar.session.visibilityState = 'visible';
  frame('ok', second);
  const resume = !mark.disabled && ar.reticle.visible && $('ar-lost').hidden && /Tap Mark/.test($('ar-target').innerText);
  mark.click();
  out.tracking = { starting, startTableRejected, fresh, pause, stillPaused, blocked, scan, early, wallRejected, tableRejected, interrupted, resume,
    aligned: ar.phase === 'guide' && ar.marks.length === 2 };
  await standAt([3.0, 0, 1.5]);
  const { alignmentPlaces } = await import('/src/ar-places.js');
  const surveyed = ['entrance', 'pillar'].map((id) => {
    const p = place(id), [x,y,z] = p.position;
    return { ...p, arMark: { position: [x, y, z - 0.5], hint: 'Aim at the floor under the sign.' } };
  });
  ar.places = alignmentPlaces(surveyed);
  ar.lastPos = null;
  ar.startGuess = surveyed[0].position;
  ar.setPhase('here');
  frame('ok');
  const waiting = mark.disabled && /under the sign/.test($('ar-step').textContent);
  frame('ok', surveyed[0].arMark.position);
  const here = !mark.disabled && /I'm here/.test($('ar-target').textContent);
  mark.click();
  frame('ok', surveyed[1].arMark.position);
  mark.click();
  out.surveyed = { waiting, here, aligned: ar.phase === 'guide' && ar.marks.length === 2 &&
    ar.marks.every((m, i) => Math.abs(m.model[2] - place(surveyed[i].id).position[2] + 0.5) < 1e-6) };
  ar.places = wayfinding.placed;
  return out;
});

let failed = 0;
const check = (ok, name, detail) => {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}  (${JSON.stringify(detail)})`);
  if (!ok) failed++;
};
const r = results;
check(r.suggestHere.place === 'entrance' && r.suggestHere.button === "I'm here", 'step 1 suggests the place nearest the 3D view', r.suggestHere);
check(r.picker.closed && r.picker.selected === 'east-gallery' &&
  !['Entrance', 'Welcome Room', 'Reading Room'].some(name => r.picker.names.includes(name)),
  'the picker accepts a different landmark and excludes nearby or upstairs points', r.picker);
check(r.refused.phase === 'point' && r.refused.marks === 1 && r.refused.start === 'entrance' && /mark again/.test(r.refused.text),
  'a misaligned second mark can be retried without losing the start', r.refused);
check(r.suggestPoint.place === 'pillar' && /Pillar, about 6\.\d m from your start/.test(r.suggestPoint.text) && r.suggestPoint.label.startsWith('Walk to'),
  'step 2 suggests an exact spot in sight, about 6 m away', r.suggestPoint);
check(r.suggestRealign.place === 'stair-entrance' && r.suggestRealign.title === 'Realign', 'realign suggests the nearest place on this floor', r.suggestRealign);
check(r.cancelRealign, 'realign pauses directions and Back restores them without applying a correction', r.cancelRealign);
check(r.aligned.phase === 'guide' && r.aligned.yawError < 0.02, 'two marks align the phone with the model', r.aligned);
check(Object.values(r.skip).every(Boolean), 'optional check excludes alignment points and other floors, Back resumes', r.skip);
check(r.offset.unchanged && /this floor/.test(r.offset.wrongLevel) && /30 cm/.test(r.offset.small) &&
  !/realign/.test(r.offset.small) && /70 cm.*realign/.test(r.offset.large),
  'independent offset warns above 50 cm without adjusting the route', r.offset);
check(r.kept.result && r.kept.after && /alignment is kept/.test(r.kept.lost),
  'the check result and alignment survive a tracking pause', r.kept);
check(/Before realigning, Welcome Room was 70 cm off/.test(r.realign.before), 'the pre-correction check stays visible after realigning', r.realign.before);
check(r.excludesCorrection, 'the last realignment cannot validate itself', r.excludesCorrection);
check(r.start.chevrons >= 5 && r.start.worst < 1e-4, 'chevrons ahead, placed in phone space by the alignment', r.start);
check(r.start.firstOnRoute !== null && r.start.firstOnRoute < 2, 'the first chevron is on the route', r.start.firstOnRoute);
check(r.start.floor === 'Ground floor' && /m · about/.test(r.start.detail) && r.start.cue, 'floor, distance, time and cue shown', r.start);
check(r.windowLoop.lost === false, 'a call without an XR frame leaves tracking as it was', r.windowLoop);
check(r.look.ahead === '' && r.look.downAhead === '' && /behind/.test(r.look.behind) && /left/.test(r.look.left)
  && /right/.test(r.look.right), 'the hint points out a route behind or beside the view', r.look);
check(/left/.test(r.faceFirst.look) && !r.faceFirst.cue && /Turn right/.test(r.faceFirst.after),
  'the visitor faces the path before seeing the next turn', r.faceFirst);
check(r.wall.points > 1 && !/No walking route/.test(r.wall.detail), 'a phone inside a wall cell still gets a route', r.wall);
check(r.stairs.cue === 'Stairs up to First floor', 'stairs announced at the entrance without the length of the flight', r.stairs);
check(r.realign.phase === 'guide' && /moved (4\d|5\d) cm/.test(r.realign.text), 'realign reports the drift it removed', r.realign);
check(/arrived/.test(r.arrived.detail) && r.arrived.floor === 'First floor' && r.arrived.chevrons === 0, 'arrival on the upper floor', r.arrived);
check(r.transfer.detail === 'Take East lift to Ground floor.' && /Exit AR.*realign/.test(r.transfer.cue),
  'a transfer gives onward instructions instead of final arrival', r.transfer);
check(/arrived/.test(r.doorOnly.detail) && !r.doorOnly.cue,
  'choosing the door itself ends the AR walk outside it', r.doorOnly);
check(r.door.detail === 'Side door' && /Exit AR.*Realign after crossing/.test(r.door.cue),
  'a separate space needs a new alignment after the door', r.door);
check(!/arrived/.test(r.below.detail) && r.below.floor === 'Ground floor', 'no arrival on the floor below while replanning', r.below);
check(!/arrived/.test(r.replanned.detail) && r.replanned.chevrons, 'arrows resume after replanning', r.replanned);
check(Object.values(r.tracking).every(Boolean), 'AR explains lost tracking, waits for a fresh floor and resumes', r.tracking);
check(Object.values(r.surveyed).every(Boolean), 'surveyed points require a visible ring and use the two marked thresholds', r.surveyed);
check(!errors.length, 'no console errors', errors);
const shot = process.argv.find((a) => a.startsWith('--shot='))?.slice(7);
if (shot) {
  // The overlay as it looks while guiding (over the 3D view here; over the camera on the phone).
  await page.evaluate(() => { document.getElementById('ar').hidden = false; });
  await page.screenshot({ path: shot });
}
await page.evaluate(() => window.showRealign());
for (const [width, height] of [[320, 568], [364, 786], [667, 375]]) {
  await page.setViewportSize({ width, height });
  const fits = await page.evaluate(() => {
    const card = document.getElementById('ar-actions');
    const controls = [...document.querySelectorAll('#ar button')].filter(el => el.offsetHeight);
    const hint = document.createElement('div');
    hint.style.cssText = 'position:fixed;inset:auto 0 0;height:90px;z-index:1000';
    document.body.append(hint);
    const fits = card.scrollHeight === card.clientHeight && controls.length === 5 && controls.every(el => {
      const b = el.getBoundingClientRect();
      return b.height >= 44 && b.top >= 0 && b.bottom <= hint.getBoundingClientRect().top && b.left >= 0 && b.right <= innerWidth &&
        el.contains(document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2));
    });
    hint.remove();
    return fits;
  });
  check(fits, 'AR controls stay tappable above the full-screen notice', { width, height });
}
await browser.close();
console.log(failed ? `${failed} failed` : 'all AR checks passed');
process.exit(failed ? 1 : 0);
