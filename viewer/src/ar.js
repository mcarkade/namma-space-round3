import * as THREE from 'three';
import { FLOOR_TOLERANCE, SPAN_TOLERANCE, align, checkMarks, shiftTo, toModel, toPhone } from './ar-math.js';
import { alignmentPair, alignmentPlaces, nearestPlace, pointTarget } from './ar-places.js';
import { ArPicker } from './ar-picker.js';
import { canWalkLastStep, cumulative, hasArrived, nextCue, pointAt, routeProgress } from './path.js';
import { nearestFloorIndex } from './nav.js';
import { wallLines } from './floor-tint.js';
import { WALK_SPEED } from './player.js';
import { onFloor } from './transfers.js';
import { metres } from './navigation-ui.js';
import { $, toast } from './ui.js';
import { say } from './voice.js';

const avgX = (touches) => [...touches].reduce((s, t) => s + t.clientX, 0) / touches.length;
const avgY = (touches) => [...touches].reduce((s, t) => s + t.clientY, 0) / touches.length;
const cm = (m) => (m < 1 ? `${Math.round(m * 100)} cm` : metres(m));

/*
 * Walking directions drawn on the real floor through the phone camera (WebXR immersive-ar, Android Chrome).
 * The visitor confirms the named place they stand at, then points at a second one that the viewer picks in sight
 * (ar-places.js); the two marks fix the turn and shift between the phone's tracking space and the model (ar-math.js). From then on the phone's position is a position in the model: the route is
 * planned on the walkable map as in the viewer, and the next few metres are drawn as chevrons on the floor.
 * Realign marks one place again to remove drift. No splats are drawn in AR; the camera image is the scene.
 */

const AHEAD = 7;         // m of route shown ahead
const SPACING = 0.7;     // m between chevrons
const FIRST = 0.8;       // m; the first chevron sits a step ahead of the feet
const OFF_ROUTE = 1.2;   // m from the route before planning again
const REPLAN_MS = 1500;
const CHECK_LIMIT = 0.5; // m of horizontal error at an independent floor point
const CHEVRONS = Math.ceil(AHEAD / SPACING);
const HAND = 1.4;        // m; phone height above the floor until a floor has been seen
const SNAP = 1.0;        // m; furthest the route start moves to reach walkable floor
const LOOK = 2;          // m along the route: the point the "path is to your left" hint looks for
const SIDE = 0.8;        // rad off the view before the hint shows (0.6 to hide it again)
const BEHIND = 2.3;      // rad: behind you
const LOST_LONG = 8000;  // ms paused before suggesting a better view

export async function arSupported() {
  try {
    return Boolean(navigator.xr) && await navigator.xr.isSessionSupported('immersive-ar');
  } catch {
    return false;
  }
}

function walkTime(distance) {
  const seconds = Math.ceil(distance / WALK_SPEED);
  return seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

function chevronGeometry() {
  const s = new THREE.Shape();
  s.moveTo(0, 0.18);
  s.lineTo(0.26, -0.08);
  s.lineTo(0.17, -0.15);
  s.lineTo(0, 0.03);
  s.lineTo(-0.17, -0.15);
  s.lineTo(-0.26, -0.08);
  s.closePath();
  return new THREE.ShapeGeometry(s).rotateX(-Math.PI / 2); // flat on the floor, pointing along -Z
}

export class ArNavigation {
  /** @param {{ wayfinding: import('./wayfinding.js').Wayfinding, onEnd: (pos: number[] | null) => void }} opts */
  constructor({ wayfinding, onEnd }) {
    this.way = wayfinding;
    this.nav = wayfinding.nav;
    this.floors = wayfinding.floors;
    this.onEnd = onEnd;
    this.overlay = $('ar');
    this.session = null;
    this.checkButton = $('ar-check');
    this.checkButton.addEventListener('click', () => this.setPhase(this.phase === 'guide' ? 'check' : 'guide'));
    $('ar-mark').addEventListener('click', () => this.mark());
    $('ar-realign').addEventListener('click', () => this.setPhase('realign'));
    $('ar-restart').addEventListener('click', () => this.setPhase('here'));
    this.picker = new ArPicker(place => {
      this.note = '';
      this.selected = place;
      this.clearTarget();
      this.showStep();
    });
    $('ar-place').addEventListener('click', () => this.picker.open(this));
    $('ar-exit').addEventListener('click', () => this.session?.end());
    this.overlay.addEventListener('touchstart', (e) => this.dragStart(e), { passive: true });
    this.overlay.addEventListener('touchmove', (e) => this.dragMove(e), { passive: true });
    this.overlay.addEventListener('touchend', () => this.dragEnd());
  }

  /**
   * Lining up by hand: the yellow lines are the foot of the model's walls. One finger sideways turns them about
   * where you stand; two fingers slide them. Put them on the real walls and the arrows are right.
   */
  dragStart(e) {
    if (this.phase !== 'guide' || !this.T || e.target.closest('button, input, select, a, [role="dialog"]')) return;
    this.drag = { touches: e.touches.length, x: avgX(e.touches), y: avgY(e.touches) };
    this.showEdges(true);
  }

  dragMove(e) {
    const d = this.drag;
    if (!d || !this.T || !this.viewer || !this.orientation) return;
    if (e.touches.length !== d.touches) { this.drag = { touches: e.touches.length, x: avgX(e.touches), y: avgY(e.touches) }; return; }
    const x = avgX(e.touches), y = avgY(e.touches), dx = x - d.x, dy = y - d.y;
    d.x = x; d.y = y;
    const P = [this.viewer[0], 0, this.viewer[2]];
    if (d.touches === 1) {
      const here = toModel(this.T, P);
      this.T = shiftTo({ yaw: this.T.yaw + (dx / innerWidth) * 0.9, t: this.T.t }, here, P);
    } else {
      const q = this.orientation;
      const right = new THREE.Vector3(1, 0, 0).applyQuaternion(q).setY(0).normalize();
      const ahead = new THREE.Vector3(0, 0, -1).applyQuaternion(q).add(new THREE.Vector3(0, 1, 0).applyQuaternion(q)).setY(0).normalize();
      const k = 3 / innerWidth; // m per pixel
      const v = right.multiplyScalar(dx * k).addScaledVector(ahead, -dy * k);
      const [rx, , rz] = toModel({ yaw: this.T.yaw, t: [0, 0, 0] }, [v.x, 0, v.z]);
      this.T = { ...this.T, t: [this.T.t[0] - rx, this.T.t[1], this.T.t[2] - rz] };
    }
    this.applyTransform();
  }

  dragEnd() {
    if (!this.drag) return;
    this.drag = null;
    this.replanAt = 0;
    this.showEdges(false, 4000);
  }

  showEdges(on, hideAfter = 0) {
    clearTimeout(this.edgeTimer);
    if (this.edges) this.edges.visible = on || hideAfter > 0;
    if (hideAfter) this.edgeTimer = setTimeout(() => { if (this.edges && !this.drag) this.edges.visible = false; }, hideAfter);
  }

  /** Call straight from a tap: the browser only opens AR inside the user's gesture. */
  async start(destination) {
    if (this.session) return;
    this.destination = destination;
    $('ar-dest').textContent = destination.name;
    $('ar-card').hidden = false;
    for (const id of ['ar-phase', 'ar-route', 'ar-step', 'ar-actions', 'ar-target', 'ar-finder', 'ar-result']) $(id).hidden = true;
    $('ar-lost').hidden = false;
    $('ar-lost').textContent = 'Opening the camera. If Chrome asks, allow camera access.';
    $('ar-exit').disabled = true;
    this.overlay.hidden = false;
    let session;
    try {
      session = await navigator.xr.requestSession('immersive-ar', {
        requiredFeatures: ['local-floor', 'hit-test', 'dom-overlay'],
        domOverlay: { root: this.overlay },
      });
    } catch (error) {
      this.overlay.hidden = true;
      throw error;
    }
    this.session = session;
    $('ar-exit').disabled = false;
    session.addEventListener('end', () => this.finish());
    try {
      this.renderer ??= this.createRenderer();
      this.renderer.xr.setReferenceSpaceType('local-floor');
      await this.renderer.xr.setSession(session);
      this.space = this.renderer.xr.getReferenceSpace();
      const viewer = await session.requestReferenceSpace('viewer');
      this.hitSource = await session.requestHitTestSource({ space: viewer });
    } catch (error) {
      console.warn('AR setup failed:', error);
      if (this.session === session) {
        toast('AR setup failed. Check Chrome and Google Play Services for AR.');
        session.end();
      }
      return;
    }
    if (this.session !== session) return;
    $('ar-actions').hidden = false;
    this.T = null;
    this.route = null;
    this.lastPos = null;
    this.viewer = this.orientation = this.hit = null;
    this.lost = true;
    this.lostLong = false;
    this.lostAt = performance.now();
    this.checked = null;
    this.startFloor = 0; // WebXR local-floor is at the level where this session began.
    this.heights = [];
    const { x, y, z } = this.way.player.pos; // where the 3D view stands: the visitor put it where they really are
    this.startGuess = [x, y, z];
    this.startYaw = this.way.player.yaw;
    this.steady = 0;
    this.marks = [];
    this.places = alignmentPlaces(this.way.placed);
    this.setPhase('start');
    session.addEventListener('visibilitychange', () => {
      if (this.session === session && session.visibilityState !== 'visible') this.pauseTracking();
    });
    // A reset can change the axes under every existing mark. Wait for a new pose and pair.
    this.space.addEventListener('reset', () => {
      if (this.session !== session) return;
      toast('Tracking restarted. Stand at your spot in the 3D view and open AR again.', 6000);
      session.end();
    });
    this.renderer.setAnimationLoop((time, frame) => this.frame(time, frame));
  }

  createRenderer() {
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.xr.enabled = true;
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera();
    const white = new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, depthTest: false });
    const contrast = new THREE.MeshBasicMaterial({
      color: 0x06212e, transparent: true, opacity: 0.8, side: THREE.DoubleSide, depthWrite: false,
    });
    this.reticle = new THREE.Group();
    const rim = new THREE.Mesh(new THREE.RingGeometry(0.088, 0.142, 40).rotateX(-Math.PI / 2), contrast);
    rim.renderOrder = -1;
    this.reticle.add(rim);
    this.reticle.add(new THREE.Mesh(new THREE.RingGeometry(0.1, 0.13, 40).rotateX(-Math.PI / 2), white));
    this.reticle.add(new THREE.Mesh(new THREE.CircleGeometry(0.02, 16).rotateX(-Math.PI / 2), white));
    this.reticle.matrixAutoUpdate = false;
    this.reticle.visible = false;
    this.scene.add(this.reticle);
    // Chevrons live in model coordinates; the group carries the model into the phone's space.
    this.routeGroup = new THREE.Group();
    this.routeGroup.matrixAutoUpdate = false;
    const material = new THREE.MeshBasicMaterial({
      color: 0x60e5ff, side: THREE.DoubleSide, transparent: true, opacity: 0.92, depthTest: false, depthWrite: false,
    });
    const geometry = chevronGeometry();
    this.chevrons = Array.from({ length: CHEVRONS }, () => {
      const m = new THREE.Mesh(geometry, material);
      const shade = new THREE.Mesh(geometry, contrast);
      shade.scale.set(1.12, 1, 1.17);
      shade.position.z = 0.025;
      m.add(shade);
      m.renderOrder = 10;
      m.visible = false;
      this.routeGroup.add(m);
      return m;
    });
    this.scene.add(this.routeGroup);
    return renderer;
  }

  canCheck(place) {
    return place.floor === this.checkFloor && !this.marks.some(({ model }) =>
      Math.hypot(...model.map((v, i) => v - place.position[i])) < CHECK_LIMIT);
  }

  /**
   * here: confirm the place you stand at (guessed from the 3D view). point: aim at a second place, picked in sight
   * of the first. check: test an independent spot. realign: correct drift at a known place. guide: walking.
   */
  setPhase(phase, note = '') {
    clearTimeout(this.flashTimer);
    this.picker?.close();
    this.phase = phase;
    this.note = note;
    // Walking needs only the route card and Exit; starting needs only one line of text.
    $('ar-actions').hidden = phase === 'guide' || phase === 'start';
    this.overlay.classList.toggle('walking', phase === 'guide' || phase === 'start');
    if (phase === 'start') {
      $('ar-phase').hidden = $('ar-result').hidden = true;
      $('ar-step').textContent = 'Hold the phone up, facing the way the 3D view faced. Lining up…';
      $('ar-step').hidden = false;
      this.updateVisibility();
      return;
    }
    if (phase === 'here') {
      if (this.T && this.lastPos) this.startFloor = this.lastPos[1] - this.T.t[1];
      this.startGuess = this.lastPos ?? this.startGuess;
      this.lastPos = null;
      this.marks = [];
      this.heights = [];
      this.checked = null;
      this.T = null;
      this.route = null;
      for (const c of this.chevrons) c.visible = false;
    }
    const origin = this.lastPos ?? this.marks[1]?.model ?? this.startGuess;
    this.realignFloor = phase === 'realign' && origin ? this.floorOf(origin[1]) : null;
    this.choices = phase === 'guide' ? [] : this.places.filter(place =>
      phase === 'here' ? this.places.some((other) => alignmentPair(place, other))
        : phase === 'check' ? this.canCheck(place)
        : phase === 'realign' ? this.realignFloor === null || place.floor === this.realignFloor
        : alignmentPair(this.marks[0].place, place));
    this.selected = phase === 'point'
      ? pointTarget(this.nav, this.choices, this.marks[0].model)?.place
      : nearestPlace(this.choices, origin);
    $('ar-place').hidden = $('ar-mark').hidden = !this.selected;
    $('ar-place').disabled = $('ar-change').hidden = this.choices.length < 2;
    $('ar-mark').textContent = phase === 'here' ? "I'm here" : 'Mark';
    this.clearTarget();
    if (phase !== 'guide') this.showLook(null);
    $('ar-realign').hidden = phase !== 'guide';
    $('ar-restart').hidden = phase !== 'realign' && phase !== 'point';
    const cancel = phase === 'check' || phase === 'realign';
    this.checkButton.textContent = cancel ? 'Back' : 'Check';
    this.checkButton.hidden = !cancel;
    $('ar-count').textContent = phase === 'here' ? '1 of 2' : phase === 'point' ? '2 of 2' : '';
    $('ar-title').textContent = {
      here: 'Confirm your start', point: 'Second place',
      check: 'Check position', realign: 'Realign', guide: '',
    }[phase];
    $('ar-phase').hidden = phase === 'guide';
    if (phase === 'guide') this.checkFloor = undefined;
    this.updateVisibility();
    $('ar-dest').textContent = this.destination.name;
    this.showResult();
    if (phase === 'realign' && !this.selected) {
      $('ar-step').textContent = 'No named places on this floor. Return to a known place or tap Start over.';
      $('ar-step').hidden = false;
    } else this.showStep();
  }

  /** The instruction for the current phase and the place chosen in the list. */
  showStep() {
    const place = this.selected;
    const name = place?.name ?? 'a named place';
    if (place) {
      const action = { here: 'You are at', point: 'Walk to', check: 'Check at', realign: 'Line up at' }[this.phase];
      $('ar-place-label').textContent = `${action} · ${this.way.floorName(place.floor)}`;
      $('ar-current').textContent = place.name;
    }
    const from = this.phase === 'point' ? this.marks[0].model : null;
    const away = place && from
      ? `, about ${metres(Math.hypot(place.position[0] - from[0], place.position[2] - from[2]))} from your start` : '';
    const change = this.choices.length > 1 ? ' Elsewhere? Tap Change.' : '';
    const aim = place?.markHint || 'Put the white circle on that spot on the floor.';
    const steps = {
      here: place?.markHint ? `Stand by ${name}. ${aim}${change}`
        : `Stand at ${name} and aim at the floor by your feet, then tap I'm here.${change}`,
      point: `Walk to ${name}${away}. Stop there. ${aim}`,
      realign: `Go to ${name}. ${aim} Mark shifts the arrows to match.`,
      check: `Go to ${name}. ${aim} This measures the offset without moving the arrows.`,
      guide: '',
    };
    $('ar-step').textContent = this.places.length ? this.note || steps[this.phase]
      : 'This scene has no named places to line up with, so AR directions are not available.';
    $('ar-step').hidden = !$('ar-step').textContent;
  }

  /** The last independent check stays on screen until the next check or Start over. */
  showResult() {
    const r = this.checked;
    const el = $('ar-result');
    el.hidden = !r || (this.phase !== 'guide' && this.phase !== 'realign');
    if (!r) return;
    const off = cm(r.error);
    const poor = r.error > CHECK_LIMIT;
    el.textContent = r.realigned ? `Before realigning, ${r.name} was ${off} off.`
      : poor ? `${r.name} was ${off} off. Check again or realign.`
      : `${r.name} was ${off} off.`;
    el.className = poor && !r.realigned ? 'warn' : '';
  }

  /** The floor at the phone: the ring if the phone looks down at its own spot, else straight below the phone. */
  feet() {
    if (!this.viewer) return null;
    const [x, y, z] = this.viewer;
    if (this.hit && Math.hypot(this.hit[0] - x, this.hit[2] - z) < 1) return this.hit.slice();
    return [x, y - HAND, z];
  }

  mark() {
    const place = this.selected;
    if (!place) return;
    const phone = this.phase === 'here' && !place.markHint ? this.feet() : this.hit?.slice();
    if (!phone || this.lost) return;
    if (this.phase === 'check') {
      const [x, y, z] = toModel(this.T, phone);
      if (!this.canCheck(place)) {
        $('ar-step').textContent = `${place.name} was used to line up, so it cannot test the result. Choose another place.`;
        return;
      }
      if (this.floorOf(y) !== place.floor || Math.abs(y - place.position[1]) > FLOOR_TOLERANCE) {
        $('ar-step').textContent = `That spot is not on this floor. Aim at the floor by ${place.name}.`;
        return;
      }
      this.checked = { name: place.name, error: Math.hypot(x - place.position[0], z - place.position[2]), realigned: false };
      this.setPhase('guide');
      return;
    }
    if (this.phase === 'realign') {
      const before = toModel(this.T, phone);
      if ((this.realignFloor !== null && place.floor !== this.realignFloor) ||
          Math.abs(before[1] - place.position[1]) > FLOOR_TOLERANCE) {
        $('ar-step').textContent = 'The mark and place are at different heights. Aim at the floor on this level or tap Start over.';
        return;
      }
      this.heights.push(this.viewerY - phone[1]);
      this.marks[2] = { place, model: place.position, phone }; // Exclude the last correction from independent checks.
      this.T = shiftTo(this.T, place.position, phone);
      this.setTransform();
      const moved = Math.hypot(...before.map((v, i) => v - place.position[i]));
      if (this.checked) this.checked.realigned = true;
      this.setPhase('guide');
      this.flash(`Realigned: moved ${cm(moved)}.`);
      return;
    }
    if (this.marks.some((m) => m.place === place)) {
      this.note = 'That place is already marked. Choose another.';
      this.showStep();
      return;
    }
    const mark = { place, model: place.position, phone };
    if (this.phase === 'here') {
      if (this.hit) this.heights.push(this.viewerY - phone[1]);
      this.marks.push(mark);
      this.setPhase('point');
      return;
    }
    const fit = align([this.marks[0], mark]);
    const problem = checkMarks(fit);
    if (problem) {
      // A bad second tap shouldn't send the visitor all the way back to the start.
      this.note = problem;
      this.clearTarget();
      this.showStep();
      return;
    }
    this.heights.push(this.viewerY - phone[1]);
    this.marks.push(mark);
    this.T = fit;
    this.setTransform();
    this.setPhase('guide');
    this.flash(`Aligned using marks ${metres(fit.phoneSpan)} apart. Follow the arrows on the floor.`, 6000);
  }

  /**
   * The visitor stood the 3D view where they really are, facing the way they face, before opening AR. The phone's
   * spot on the floor becomes that spot and its heading that heading: no marks to take.
   */
  alignFromView() {
    const q = this.orientation;
    const f = new THREE.Vector3(0, 0, -1).applyQuaternion(new THREE.Quaternion(q.x, q.y, q.z, q.w));
    const yaw = this.startYaw - Math.atan2(-f.x, -f.z);
    const [px, , pz] = this.viewer;
    this.T = shiftTo({ yaw, t: [0, 0, 0] }, this.startGuess, [px, 0, pz]);
    this.setTransform();
    if (!this.edges || this.edgesY !== this.startGuess[1]) {
      this.edges?.geometry.dispose();
      if (this.edges) this.routeGroup.remove(this.edges);
      this.edgesY = this.startGuess[1];
      this.edges = new THREE.LineSegments(wallLines(this.nav, this.edgesY),
        new THREE.LineBasicMaterial({ color: 0xffd23f, transparent: true, depthTest: false, depthWrite: false }));
      this.edges.renderOrder = 5;
      this.routeGroup.add(this.edges);
    }
    this.setPhase('guide');
    this.showEdges(true, 12000);
    this.flash('Yellow lines off the walls? Swipe to turn, two fingers to slide.', 8000);
  }

  flash(text, duration = 4000) {
    $('ar-step').textContent = text;
    $('ar-step').hidden = false;
    clearTimeout(this.flashTimer);
    this.flashTimer = setTimeout(() => { if (this.phase === 'guide') $('ar-step').hidden = true; }, duration);
  }

  /** Model to phone: the inverse of model = Ry(yaw) * phone + t. */
  setTransform() {
    this.replanAt = 0;
    this.route = null;
    this.arrived = false;
    this.direction('');
    $('ar-detail').textContent = 'Finding a walking route…';
    $('ar-cue').textContent = '';
    this.applyTransform();
  }

  applyTransform() {
    const { yaw, t } = this.T;
    this.routeGroup.matrix.makeRotationY(-yaw).multiply(new THREE.Matrix4().makeTranslation(-t[0], -t[1], -t[2]));
    this.routeGroup.matrixWorldNeedsUpdate = true;
  }

  floorOf(y) {
    const i = nearestFloorIndex(this.floors, y);
    return Math.abs(this.floors[i].y - y) < FLOOR_TOLERANCE ? i : null;
  }

  updateVisibility() {
    const guide = Boolean(this.T && !this.lost && this.phase === 'guide');
    this.routeGroup.visible = guide;
    $('ar-route').hidden = !guide;
    $('ar-floor').hidden = !this.T || this.lost;
    $('ar-lost').hidden = !this.lost;
    $('ar-realign').disabled = this.lost;
    this.checkButton.disabled = this.lost && this.phase === 'guide';
    if (this.lost) $('ar-lost').textContent = this.lostText();
    if (!guide) this.showLook(null);
  }

  /** What to do while the phone cannot track, and that nothing already marked is lost. */
  lostText() {
    const kept = this.T ? ' Your alignment is kept.' : this.marks?.length ? ' Your start is kept.' : '';
    if (this.lostLong) {
      return `Still paused. Aim at a well-lit door frame, sign or patterned floor.${kept}`;
    }
    if (!this.viewer) return 'Getting ready. Hold still, then move the phone slowly from side to side with the floor and a doorway in view.';
    return `Tracking paused. Stand still and move the phone slowly from side to side with a door frame in view.${kept}`;
  }

  pauseTracking() {
    this.lost = true;
    this.lostAt = performance.now();
    this.lostLong = false;
    this.arrived = false;
    if (this.phase === 'guide') $('ar-step').hidden = true;
    this.clearTarget();
    this.updateVisibility();
  }

  frame(time, frame) {
    // setAnimationLoop after setSession also restarts three's window loop, which calls in without an XR frame.
    if (!frame) return;
    const visibility = this.session?.visibilityState;
    const pose = (!visibility || visibility === 'visible') && frame.getViewerPose(this.space);
    const p = pose && pose.transform.position;
    if (p && !pose.emulatedPosition && Number.isFinite(p.x + p.y + p.z)) {
      this.viewer = [p.x, p.y, p.z];
      this.viewerY = p.y;
      this.orientation = pose.transform.orientation;
      if (this.lost) {
        this.lost = this.lostLong = false;
        this.updateVisibility();
      }
      if (this.phase === 'start') {
        if (++this.steady >= 20) this.alignFromView();
      } else if (this.phase !== 'guide') {
        this.updateHit(frame);
        this.markReady();
      }
      if (this.T && this.phase !== 'check') this.guide(time);
    } else if (!this.lost) this.pauseTracking();
    else if (!this.lostLong && performance.now() - this.lostAt > LOST_LONG) {
      this.lostLong = true;
      this.updateVisibility();
    }
    this.renderer.render(this.scene, this.camera);
  }

  clearTarget() {
    this.hit = null;
    this.reticle.visible = false;
    this.markReady();
  }

  /**
   * Keep the button name stable and say beside it why it is off. Tracking the phone and finding a floor are
   * separate tasks. The second mark also waits until the ring is about as far from the start as the place is,
   * the same spacing test align() applies, so the visitor sees it while walking rather than after tapping.
   */
  markReady() {
    const place = this.phase === 'guide' ? null : this.selected;
    const useFeet = this.phase === 'here' && !place?.markHint;
    const tracking = Boolean(place && !this.lost && this.viewer);
    const button = $('ar-mark');
    let hint = '';
    let ready = tracking && useFeet;
    if (place && !tracking) {
      hint = this.viewer ? `${button.textContent} returns when tracking resumes.`
        : `${button.textContent} turns on once tracking starts.`;
    } else if (tracking && !useFeet && !this.hit) {
      hint = 'Point the phone at the floor until a white circle appears.';
    } else if (tracking && !useFeet) {
      const gap = this.gap(place);
      ready = !gap;
      hint = gap || `Circle on the spot? Tap ${button.textContent}.`;
    }
    if (button.disabled === ready) button.disabled = !ready;
    const target = $('ar-target');
    if (target.textContent !== hint) target.textContent = hint;
    target.hidden = !hint;
    const kind = place && !tracking ? 'wait' : '';
    if (target.className !== kind) target.className = kind;
    const scan = tracking && !useFeet && !this.hit;
    if ($('ar-finder').hidden === scan) $('ar-finder').hidden = !scan;
  }

  /** For the second mark: how far the ring is from the start against the place's distance, or '' when it matches. */
  gap(place) {
    const first = this.marks[0];
    if (this.phase !== 'point' || !first) return '';
    const ring = Math.hypot(this.hit[0] - first.phone[0], this.hit[2] - first.phone[2]);
    const want = Math.hypot(place.position[0] - first.model[0], place.position[2] - first.model[2]);
    if (Math.abs(ring / want - 1) <= SPAN_TOLERANCE) return '';
    const progress = `${ring.toFixed(1)} of ${metres(want)} from your start`;
    return ring < want ? `Keep walking · ${progress}` : `Too far, step back · ${progress}`;
  }

  direction(kind) {
    const icon = $('ar-direction');
    if (icon.className !== kind) icon.className = kind;
  }

  /**
   * Points out the route when it is out of view (behind you, or to one side), as just after aligning.
   * The phone's facing is its forward plus its top edge: level, the forward wins; looking down at the floor,
   * the top edge points where you are heading.
   */
  showLook(model) {
    let text = '';
    const q = this.orientation;
    if (model && q && this.viewer) {
      const [x, , z] = toPhone(this.T, model);
      const dx = x - this.viewer[0], dz = z - this.viewer[2];
      const facing = new THREE.Vector3(0, 0, -1).applyQuaternion(q).add(new THREE.Vector3(0, 1, 0).applyQuaternion(q));
      if (Math.hypot(dx, dz) > 0.5 && Math.hypot(facing.x, facing.z) > 0.1) {
        const off = Math.atan2(facing.z * dx - facing.x * dz, facing.x * dx + facing.z * dz); // + is to the left
        const shown = !$('ar-look').hidden;
        if (Math.abs(off) > BEHIND) {
          text = 'The path is behind you';
          this.direction('behind');
        } else if (Math.abs(off) > (shown ? 0.6 : SIDE)) {
          text = `The path is to your ${off > 0 ? 'left' : 'right'}`;
          this.direction(off > 0 ? 'face-left' : 'face-right');
        }
      }
    }
    const look = $('ar-look');
    if (look.textContent !== text) look.textContent = text;
    look.hidden = !text;
    return Boolean(text);
  }

  /** An upward-facing surface also needs to match the selected landmark's floor height. */
  updateHit(frame) {
    this.hit = null;
    if (this.selected && this.hitSource) {
      const first = this.marks[0];
      const expectedY = this.T ? this.selected.position[1] - this.T.t[1]
        : first ? first.phone[1] + this.selected.position[1] - first.model[1] : this.startFloor ?? 0;
      for (const result of frame.getHitTestResults(this.hitSource)) {
        const pose = result.getPose(this.space);
        if (!pose || pose.emulatedPosition) continue;
        const m = pose.transform.matrix;
        if (!Number.isFinite(m[5] + m[12] + m[13] + m[14])) continue;
        if (m[5] < 0.85 || this.viewerY - m[13] < 0.4) continue;
        if (Math.abs(m[13] - expectedY) > FLOOR_TOLERANCE) continue;
        const range = this.selected.markHint ? 2.5 : this.phase === 'here' ? 1 : Infinity;
        if (Math.hypot(m[12] - this.viewer[0], m[14] - this.viewer[2]) > range) continue;
        this.hit = [m[12], m[13], m[14]];
        this.reticle.matrix.fromArray(m);
        this.reticle.matrixWorldNeedsUpdate = true;
        break;
      }
    }
    this.reticle.visible = Boolean(this.hit);
  }

  guide(time) {
    const cam = toModel(this.T, this.viewer);
    const height = this.heights.length ? this.heights.reduce((a, h) => a + h, 0) / this.heights.length : HAND;
    const guess = cam[1] - height;
    const { nav } = this;
    // Drift or a tight doorway can put the phone inside a wall cell, and a route cannot start there:
    // plan from the nearest spot on the same floor that the body fits (within SNAP).
    const measured = { x: cam[0], y: guess, z: cam[2] };
    const snapped = nav.place(cam[0], cam[2], guess, SNAP, 0.6);
    const pos = snapped ?? measured;
    const foot = pos.y;
    this.lastPos = [pos.x, pos.y, pos.z];
    const level = this.floorOf(foot);
    if (this.phase === 'realign' && level !== this.realignFloor) this.setPhase('realign');
    if (this.phase === 'guide' && level !== this.checkFloor) {
      this.checkFloor = level;
      this.checkButton.hidden = !this.places.some((p) => this.canCheck(p));
    }
    const floor = nearestFloorIndex(this.floors, foot);
    $('ar-floor').textContent = level === null && this.floors.length > 1 ? 'Between floors' : this.way.floorName(floor);
    if (this.phase === 'realign') return;

    const route = this.route;
    const progress = route ? routeProgress(route.points, pos) : null;
    const goal = route?.points.at(-1);
    const onTargetFloor = Boolean(goal && snapped && floor === this.destination.floor);
    this.arrived = onTargetFloor && hasArrived(nav, pos, goal, { floor, places: this.way.placed, measured, wasHere: this.arrived });
    if (this.arrived) {
      for (const c of this.chevrons) c.visible = false;
      this.showLook(null);
      // When the door itself is the destination, the physical walk ends outside it.
      const leg = this.way.transfer;
      const transfer = leg?.doorway && !leg.goal ? null : leg;
      this.direction(transfer ? '' : 'arrived');
      $('ar-detail').textContent = transfer?.instruction ?? 'You have arrived';
      say(transfer?.instruction ?? `You have arrived at ${this.destination.name}`);
      $('ar-cue').textContent = transfer?.doorway ? 'Exit AR here. Realign after crossing.'
        : transfer ? 'Exit AR, then realign on the other side.' : '';
      return;
    }
    // The last bend or an entire crossing to another door can fit before the first regular chevron.
    const remaining = route ? Math.max(0, this.along.at(-1) - progress.along) : Infinity;
    let lastStep = null;
    if (remaining <= FIRST && onTargetFloor) {
      for (let i = route.points.length - 1; i > progress.index; i--) {
        if (!canWalkLastStep(nav, pos, route.points[i], { measured })) continue;
        lastStep = route.points[i];
        break;
      }
    }
    if (lastStep) {
      const [x, y, z] = lastStep;
      for (const c of this.chevrons) c.visible = false;
      const arrow = this.chevrons[0];
      arrow.visible = true;
      arrow.position.set(x, y + 0.02, z);
      arrow.rotation.y = Math.atan2(cam[0] - x, cam[2] - z);
      if (!this.showLook(lastStep)) this.direction('straight');
      $('ar-detail').textContent = metres(Math.max(remaining, Math.hypot(cam[0] - x, cam[2] - z)));
      $('ar-cue').textContent = `Continue to ${this.destination.name}`;
      return;
    }
    if (!route || progress.nearest2 > OFF_ROUTE ** 2 || remaining <= FIRST) {
      for (const c of this.chevrons) c.visible = false;
      this.direction('');
      this.showLook(null);
      if (route) {
        $('ar-cue').textContent = '';
        if (onTargetFloor && canWalkLastStep(nav, pos, goal)) {
          // Replanning from the same snapped point cannot fix a conflict with the measured pose.
          $('ar-detail').textContent = 'Check your position or realign at a named place.';
          return;
        }
        this.route = null;
        $('ar-detail').textContent = 'Updating directions…';
      }
      if (!this.planning && !(time < this.replanAt)) this.plan(pos, time);
      return;
    }
    const along = this.along;
    const end = along.at(-1);
    for (let k = 0; k < CHEVRONS; k++) {
      const s = progress.along + FIRST + k * SPACING;
      const c = this.chevrons[k];
      c.visible = s < Math.min(end, progress.along + AHEAD);
      if (!c.visible) continue;
      const [x, y, z] = pointAt(route.points, s, along);
      const a = pointAt(route.points, s - 0.25, along), b = pointAt(route.points, s + 0.25, along);
      c.position.set(x, y + 0.02, z);
      c.rotation.y = Math.atan2(-(b[0] - a[0]), -(b[2] - a[2]));
    }
    const facingAway = this.showLook(pointAt(route.points, Math.min(end, progress.along + LOOK), along));
    const detail = `${metres(remaining)} · about ${walkTime(remaining)}`;
    const cue = nextCue(route.points, progress.along, (y) => this.floorOf(y), 25, along);
    const here = level ?? floor;
    // First face the route. The next bend is relative to the route, not the phone.
    let text = '';
    if (!facingAway && cue.kind === 'floor') {
      const direction = this.floors[cue.to].y > this.floors[here].y ? 'up' : 'down';
      this.direction(direction);
      text = `Stairs ${direction} to ${this.way.floorName(cue.to)}${cue.in < 1.5 ? '' : ` in ${metres(cue.in)}`}`;
    } else if (!facingAway) {
      this.direction(cue.kind);
      text = cue.kind === 'straight' ? `Straight on${cue.in > 1 ? ` for ${metres(cue.in)}` : ''}`
        : `Turn ${cue.kind} ${cue.in < 1.5 ? 'now' : `in ${metres(cue.in)}`}`;
    }
    if ($('ar-detail').textContent !== detail) $('ar-detail').textContent = detail;
    if ($('ar-cue').textContent !== text) $('ar-cue').textContent = text;
    if (cue.kind === 'floor' && !facingAway) say(text.replace(/ in .*$/, ''));
    else if ((cue.kind === 'left' || cue.kind === 'right') && !facingAway && cue.in < 3) {
      say(`Turn ${cue.kind} ${cue.in < 1.5 ? 'now' : 'ahead'}`);
    }
  }

  async plan(pos, time) {
    this.planning = true;
    this.replanAt = time + REPLAN_MS;
    const alignment = this.T;
    try {
      const route = await this.way.find([pos.x, pos.y, pos.z], this.way.targetOf(this.destination));
      if (!this.session || this.T !== alignment) return;
      if (route.exact && (!this.way.transfer?.exit || onFloor(route, this.destination.floor))) {
        this.route = route;
        this.along = cumulative(route.points);
      } else {
        this.route = null;
        $('ar-detail').textContent = 'No walking route from here. Realign at a named place.';
      }
    } catch (error) {
      console.warn('AR route failed:', error);
      if (this.session && this.T === alignment) $('ar-detail').textContent = 'Could not find a route. Realign at a named place.';
    } finally {
      this.planning = false;
    }
  }

  finish() {
    this.picker.close();
    this.hitSource?.cancel();
    this.hitSource = null;
    this.renderer?.setAnimationLoop(null);
    this.session = null;
    this.overlay.hidden = true;
    clearTimeout(this.flashTimer);
    this.onEnd(this.T ? this.lastPos : null);
  }
}
