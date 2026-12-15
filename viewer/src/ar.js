import * as THREE from 'three';
import { FLOOR_TOLERANCE, align, checkMarks, shiftTo, toModel, toPhone } from './ar-math.js';
import { alignmentPair, inSight, nearestPlace, pointTarget } from './ar-places.js';
import { canWalkLastStep, cumulative, hasArrived, nextCue, pointAt, routeProgress } from './path.js';
import { nearestFloorIndex } from './nav.js';
import { WALK_SPEED } from './player.js';
import { onFloor } from './transfers.js';
import { metres } from './navigation-ui.js';
import { $, toast } from './ui.js';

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
    this.checkButton = document.createElement('button');
    this.checkButton.type = 'button';
    this.checkButton.hidden = true;
    this.checkButton.addEventListener('click', () => this.setPhase(this.phase === 'guide' ? 'check' : 'guide'));
    $('ar-realign').after(this.checkButton);
    $('ar-mark').addEventListener('click', () => this.mark());
    $('ar-realign').addEventListener('click', () => this.setPhase('realign'));
    $('ar-restart').addEventListener('click', () => this.setPhase('here'));
    $('ar-place').addEventListener('change', () => this.showStep());
    $('ar-exit').addEventListener('click', () => this.session?.end());
  }

  /** Call straight from a tap: the browser only opens AR inside the user's gesture. */
  async start(destination) {
    if (this.session) return;
    this.destination = destination;
    $('ar-card').hidden = $('ar-floor').hidden = $('ar-look').hidden = true;
    $('ar-lost').hidden = false;
    $('ar-lost').textContent = 'Starting the camera…';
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
    $('ar-card').hidden = false;
    this.T = null;
    this.route = null;
    this.lastPos = null;
    this.viewer = this.orientation = this.hit = null;
    this.lost = true;
    this.heights = [];
    this.floorY = null;
    const { x, y, z } = this.way.player.pos; // where the 3D view stands: usually the entrance
    this.startGuess = [x, y, z];
    this.fillPlaces();
    this.setPhase('here');
    this.renderer.setAnimationLoop((time, frame) => this.frame(time, frame));
  }

  createRenderer() {
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.xr.enabled = true;
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera();
    const white = new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.9 });
    this.reticle = new THREE.Group();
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
      m.renderOrder = 10;
      m.visible = false;
      this.routeGroup.add(m);
      return m;
    });
    this.scene.add(this.routeGroup);
    return renderer;
  }

  fillPlaces() {
    const places = this.way.placed.slice().sort((a, b) => a.floor - b.floor || a.name.localeCompare(b.name));
    this.places = places;
    $('ar-place').replaceChildren(...places.map((p, i) => {
      const option = document.createElement('option');
      option.value = String(i);
      option.textContent = `${p.name} · ${this.way.floorName(p.floor)}`;
      return option;
    }));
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
    this.phase = phase;
    this.note = note;
    if (phase === 'here') {
      this.startGuess = this.lastPos ?? this.startGuess;
      this.lastPos = null;
      this.floorY = null;
      this.marks = [];
      this.heights = [];
      this.T = null;
      this.route = null;
      for (const c of this.chevrons) c.visible = false;
    }
    this.realignFloor = phase === 'realign' && this.lastPos ? this.floorOf(this.lastPos[1]) : null;
    const options = $('ar-place').options;
    const choices = this.places.filter((place, i) => {
      const usable = phase === 'here' ? this.places.some((other) => alignmentPair(place, other))
        : phase === 'check' ? this.canCheck(place)
        : phase === 'realign' ? this.realignFloor === null || place.floor === this.realignFloor
        : phase !== 'point' || alignmentPair(this.marks[0].place, place);
      options[i].disabled = !usable;
      return usable;
    });
    let pick = null;
    if (phase === 'here') pick = nearestPlace(choices, this.startGuess);
    else if (phase === 'point') pick = pointTarget(this.nav, choices, this.marks[0].place.position)?.place;
    else if ((phase === 'realign' || phase === 'check') && this.lastPos) {
      pick = nearestPlace(choices, this.lastPos);
    }
    if (pick) $('ar-place').value = String(this.places.indexOf(pick));
    const noPlace = phase === 'realign' && !choices.length;
    $('ar-place-row').hidden = $('ar-mark').hidden = phase === 'guide' || noPlace;
    $('ar-place-label').textContent = phase === 'here' ? 'You are at' : 'Point at';
    $('ar-mark').textContent = phase === 'here' ? "I'm here" : 'Mark';
    $('ar-mark').disabled = false;
    if (phase !== 'guide') this.showLook(null);
    $('ar-realign').hidden = phase !== 'guide';
    $('ar-restart').hidden = phase !== 'realign' && phase !== 'point';
    const cancel = phase === 'check' || phase === 'realign';
    this.checkButton.textContent = cancel ? 'Back' : 'Check';
    this.checkButton.hidden = !cancel;
    $('ar-phase').textContent = {
      here: '1 of 2 · Starting point', point: '2 of 2 · Second point',
      check: 'Check position', realign: 'Realign', guide: '',
    }[phase];
    $('ar-phase').hidden = phase === 'guide';
    if (phase === 'guide') this.checkFloor = undefined;
    this.updateVisibility();
    $('ar-dest').textContent = this.destination.name;
    if (noPlace) {
      $('ar-step').textContent = 'No named places on this floor. Return to a known place or tap Start over.';
      $('ar-step').hidden = false;
    } else this.showStep();
  }

  /** The instruction for the current phase and the place chosen in the list. */
  showStep() {
    const place = this.places[Number($('ar-place').value)];
    const from = this.phase === 'point' ? this.marks[0].place.position : this.lastPos;
    const d = place && from ? Math.hypot(place.position[0] - from[0], place.position[2] - from[2]) : null;
    const away = d === null ? '' : d < 1.5 ? ', next to you' : `, about ${metres(d)} away`;
    const seen = place && from && inSight(this.nav, from, place.position);
    const steps = {
      here: 'Choose where you’re standing. Aim at the floor by your feet.',
      point: `${seen ? 'Find' : 'Walk to'} ${place?.name ?? 'a second place'}${away}. Aim the ring at its floor point and tap Mark.`,
      realign: 'Aim at the selected floor point. Mark shifts the arrows to match it.',
      check: 'Aim at a different landmark on this floor. Mark measures the offset without moving the arrows.',
      guide: '',
    };
    $('ar-step').textContent = this.places.length ? [this.note, steps[this.phase]].filter(Boolean).join(' ')
      : 'This scene has no named places to line up with, so AR directions are not available.';
    $('ar-step').hidden = !$('ar-step').textContent;
  }

  /** The floor at the phone: the ring if the phone looks down at its own spot, else straight below the phone. */
  feet() {
    if (!this.viewer) return null;
    const [x, y, z] = this.viewer;
    if (this.hit && Math.hypot(this.hit[0] - x, this.hit[2] - z) < 1) return this.hit.slice();
    return [x, this.floorY ?? y - HAND, z];
  }

  mark() {
    const place = this.places[Number($('ar-place').value)];
    if (!place) return;
    const phone = this.phase === 'here' ? this.feet() : this.hit?.slice();
    if (!phone || this.lost) {
      $('ar-step').textContent = this.phase === 'here'
        ? 'Tracking is not ready yet. Point the phone at the floor and move it slowly.'
        : 'No floor under the ring yet. Point the phone at the floor and move it slowly.';
      return;
    }
    if (this.phase === 'check') {
      const [x, y, z] = toModel(this.T, phone);
      if (!this.canCheck(place) || this.floorOf(y) !== place.floor) {
        $('ar-step').textContent = 'Choose a different spot on this floor or go back to realign.';
        return;
      }
      const error = Math.hypot(x - place.position[0], z - place.position[2]);
      const result = `${place.name} · ${cm(error)} horizontal offset.`;
      this.setPhase('guide');
      this.flash(error > CHECK_LIMIT ? result + ' Check again or realign.' : result, 12000);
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
      this.setPhase('guide');
      this.flash(`Realigned: moved ${cm(moved)}.`);
      return;
    }
    if (this.marks.some((m) => m.place === place)) {
      this.note = 'That place is already marked. Choose another.';
      this.showStep();
      return;
    }
    if (this.floorY !== null || this.phase !== 'here') this.heights.push(this.viewerY - phone[1]);
    this.marks.push({ place, model: place.position, phone });
    if (this.marks.length < 2) {
      this.setPhase('point');
      return;
    }
    const fit = align(this.marks);
    const problem = checkMarks(fit);
    if (problem) {
      this.setPhase('here', problem);
      return;
    }
    this.T = fit;
    this.setTransform();
    this.setPhase('guide');
    this.flash(`Aligned. Spacing differs from the map by ${cm(Math.abs(fit.phoneSpan - fit.modelSpan))}.`);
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
    $('ar-detail').textContent = 'Finding a walking route…';
    $('ar-cue').textContent = '';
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
    if (this.lost) $('ar-lost').textContent = this.viewer
      ? 'Tracking lost. Stop and aim at the floor.' : 'Move the phone slowly to find the floor.';
    if (!guide) this.showLook(null);
  }

  frame(time, frame) {
    // setAnimationLoop after setSession also restarts three's window loop, which calls in without an XR frame.
    if (!frame) return;
    const wasLost = this.lost;
    const pose = frame.getViewerPose(this.space);
    if (pose) {
      const p = pose.transform.position;
      this.viewer = [p.x, p.y, p.z];
      this.viewerY = p.y;
      this.orientation = pose.transform.orientation;
      this.lost = Boolean(pose.emulatedPosition);
    } else {
      this.lost = true;
    }
    if (this.lost !== wasLost) {
      this.arrived = false;
      if (this.lost && this.phase === 'guide') $('ar-step').hidden = true;
      this.updateVisibility();
    }
    this.updateHit(frame);
    if (this.phase !== 'guide') this.markReady();
    if (this.T && !this.lost && this.phase !== 'check') this.guide(time);
    this.renderer.render(this.scene, this.camera);
  }

  /** The mark button says what it is waiting for, so a tap never lands before tracking or the ring is ready. */
  markReady() {
    const here = this.phase === 'here';
    const ready = here ? Boolean(this.viewer) && !this.lost : Boolean(this.hit);
    const label = ready ? (here ? "I'm here" : 'Mark') : here ? 'Starting tracking…' : 'Find floor…';
    const button = $('ar-mark');
    if (button.textContent !== label) button.textContent = label;
    if (button.disabled === ready) button.disabled = !ready;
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
        if (Math.abs(off) > BEHIND) text = 'The path is behind you';
        else if (Math.abs(off) > (shown ? 0.6 : SIDE)) text = `The path is to your ${off > 0 ? 'left' : 'right'}`;
      }
    }
    const look = $('ar-look');
    if (look.textContent !== text) look.textContent = text;
    look.hidden = !text;
    return Boolean(text);
  }

  /** The floor point under the ring: an upward-facing hit at least 40 cm below the phone. */
  updateHit(frame) {
    this.hit = null;
    const marking = this.phase !== 'guide';
    if (marking && frame && this.hitSource && !this.lost) {
      for (const result of frame.getHitTestResults(this.hitSource)) {
        const m = result.getPose(this.space)?.transform.matrix;
        if (!m || m[5] < 0.85 || this.viewerY - m[13] < 0.4) continue;
        this.hit = [m[12], m[13], m[14]];
        if (this.phase !== 'check') this.floorY = m[13];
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
    this.arrived = onTargetFloor && hasArrived(nav, pos, goal, { floor, places: this.places, measured, wasHere: this.arrived });
    if (this.arrived) {
      for (const c of this.chevrons) c.visible = false;
      this.showLook(null);
      const transfer = this.way.transfer;
      $('ar-detail').textContent = transfer?.instruction ?? 'You have arrived';
      $('ar-cue').textContent = transfer ? 'Exit AR, then realign on the other side.' : '';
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
      this.showLook(lastStep);
      $('ar-detail').textContent = metres(Math.max(remaining, Math.hypot(cam[0] - x, cam[2] - z)));
      $('ar-cue').textContent = `Continue to ${this.destination.name}`;
      return;
    }
    if (!route || progress.nearest2 > OFF_ROUTE ** 2 || remaining <= FIRST) {
      for (const c of this.chevrons) c.visible = false;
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
    if (cue.kind === 'floor') {
      text = `Stairs ${this.floors[cue.to].y > this.floors[here].y ? 'up' : 'down'} to ${this.way.floorName(cue.to)}${cue.in < 1.5 ? '' : ` in ${metres(cue.in)}`}`;
    } else if (!facingAway) {
      text = cue.kind === 'straight' ? `Straight on${cue.in > 1 ? ` for ${metres(cue.in)}` : ''}`
        : `Turn ${cue.kind} ${cue.in < 1.5 ? 'now' : `in ${metres(cue.in)}`}`;
    }
    if ($('ar-detail').textContent !== detail) $('ar-detail').textContent = detail;
    if ($('ar-cue').textContent !== text) $('ar-cue').textContent = text;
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
    this.hitSource?.cancel();
    this.hitSource = null;
    this.renderer?.setAnimationLoop(null);
    this.session = null;
    this.overlay.hidden = true;
    clearTimeout(this.flashTimer);
    this.onEnd(this.T ? this.lastPos : null);
  }
}
