// Keyboard, mouse-look and touch input. Produces movement axes and look deltas;
// knows nothing about the camera or the scene.
const MOVE_KEYS = new Set([
  'KeyW', 'KeyA', 'KeyS', 'KeyD', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight',
  'ShiftLeft', 'ShiftRight', 'KeyB',
]);
const TOUCH_GAIN = 2.5; // touch drag px count this much more than mouse px (look sensitivity is shared)
const STICK_RADIUS = 56; // px
const STICK_DEADZONE = 0.12;
const TAP_HOLD = 0.12; // s: shortest time a movement key counts as held

export class Input {
  /**
   * @param {object} o
   * @param {() => boolean} o.isActive  true while the player is in control
   * @param {(dx:number, dy:number) => void} o.onLook  raw pixel deltas
   * @param {HTMLElement} o.view  the 3D view: a drag-look starts on it, not on a panel over it
   */
  constructor({ isActive, onLook, view }) {
    this.view = view;
    this.isActive = isActive;
    this.onLook = onLook;
    this.keys = new Set();
    this.downAt = new Map(); // key code -> time it went down (ms)
    this.tapTimers = new Map(); // key code -> pending release of a quick tap
    this.stick = { x: 0, y: 0 };
    this.dragLook = false; // mouse-drag look when pointer lock is unavailable
    this.dragging = false; // the left button went down on the view and is still held
    this._bind();
  }

  reset() {
    this.keys.clear();
    this.downAt.clear();
    for (const t of this.tapTimers.values()) clearTimeout(t);
    this.tapTimers.clear();
    this.stick.x = this.stick.y = 0;
    this.resetTouch?.();
  }

  axes() {
    const k = this.keys;
    const down = (c) => (k.has(c) ? 1 : 0);
    const fwd = down('KeyW') + down('ArrowUp') - down('KeyS') - down('ArrowDown');
    const right = down('KeyD') - down('KeyA');
    return {
      fwd: clamp(fwd + this.stick.y, -1, 1),
      right: clamp(right + this.stick.x, -1, 1),
      turn: down('ArrowRight') - down('ArrowLeft'), // arrow keys turn, for walking without the mouse
      fast: k.has('ShiftLeft') || k.has('ShiftRight'),
    };
  }

  /** B held: show the walkable floor whatever the tint setting. */
  get showFloor() {
    return this.keys.has('KeyB');
  }

  _bind() {
    window.addEventListener('keydown', (e) => {
      if (!this.isActive() || e.ctrlKey || e.metaKey || e.altKey || isEditable(e.target)) return;
      if (MOVE_KEYS.has(e.code)) {
        if (!e.repeat || !this.downAt.has(e.code)) this.downAt.set(e.code, performance.now());
        this.keys.add(e.code);
        e.preventDefault();
      }
    });
    window.addEventListener('keyup', (e) => {
      // A quick tap can start and end between two frames, and the walk would never see it. Hold such a key
      // until it has been down TAP_HOLD s, so every tap takes a short step (about 14 cm).
      const since = this.downAt.get(e.code);
      const left = since === undefined ? 0 : since + TAP_HOLD * 1000 - performance.now();
      this.downAt.delete(e.code);
      if (left <= 0 || !this.keys.has(e.code)) return this.keys.delete(e.code);
      clearTimeout(this.tapTimers.get(e.code));
      this.tapTimers.set(e.code, setTimeout(() => {
        this.tapTimers.delete(e.code);
        if (!this.downAt.has(e.code)) this.keys.delete(e.code);
      }, left));
    });
    window.addEventListener('blur', () => this.reset());
    // An open context menu takes the keyboard without blurring the window, so the keyup of a held key never
    // arrives and the walker keeps going. The 3D view suppresses its menu; any other one drops held keys.
    window.addEventListener('contextmenu', (e) => e.defaultPrevented || this.reset());
    document.addEventListener('visibilitychange', () => document.hidden && this.reset());

    this.view.addEventListener('mousedown', (e) => { if (e.button === 0) this.dragging = true; });
    window.addEventListener('mouseup', (e) => { if (e.button === 0) this.dragging = false; });

    // Pointer-locked mouse look. Chrome occasionally emits a huge spurious delta; clamp it.
    document.addEventListener('mousemove', (e) => {
      if (!this.isActive()) return;
      if (document.pointerLockElement || (this.dragLook && this.dragging && e.buttons & 1)) {
        this.onLook(clamp(e.movementX, -250, 250), clamp(e.movementY, -250, 250));
      }
    });
  }

  /** Virtual joystick (left half) and drag-to-look (right half) for touch devices. */
  enableTouch(zoneLeft, zoneRight, stickEl, knobEl) {
    let stickId = null;
    let origin = null;
    let lookId = null;
    let last = null;
    const rest = () => { // back to its resting place in the corner (style.css)
      stickEl.classList.remove('on');
      stickEl.style.left = stickEl.style.top = '';
      knobEl.style.transform = 'translate(-50%, -50%)';
    };
    this.resetTouch = () => {
      stickId = lookId = null;
      origin = last = null;
      rest();
    };

    zoneLeft.addEventListener('pointerdown', (e) => {
      if (stickId !== null || !this.isActive()) return;
      stickId = e.pointerId;
      origin = { x: e.clientX, y: e.clientY };
      capture(zoneLeft, e.pointerId);
      stickEl.style.left = `${origin.x}px`;
      stickEl.style.top = `${origin.y}px`;
      stickEl.classList.add('on');
      knobEl.style.transform = 'translate(-50%, -50%)';
    });
    zoneLeft.addEventListener('pointermove', (e) => {
      if (e.pointerId !== stickId || !this.isActive()) return;
      let dx = e.clientX - origin.x;
      let dy = e.clientY - origin.y;
      const d = Math.hypot(dx, dy);
      if (d > STICK_RADIUS) {
        dx = (dx / d) * STICK_RADIUS;
        dy = (dy / d) * STICK_RADIUS;
      }
      knobEl.style.transform = `translate(calc(-50% + ${dx}px), calc(-50% + ${dy}px))`;
      const nx = dx / STICK_RADIUS;
      const ny = -dy / STICK_RADIUS;
      const m = Math.hypot(nx, ny);
      if (m < STICK_DEADZONE) this.stick.x = this.stick.y = 0;
      else {
        const s = (m - STICK_DEADZONE) / (1 - STICK_DEADZONE) / m;
        this.stick.x = nx * s;
        this.stick.y = ny * s;
      }
    });
    const endStick = (e) => {
      if (e.pointerId !== stickId) return;
      stickId = null;
      this.stick.x = this.stick.y = 0;
      rest();
    };
    zoneLeft.addEventListener('pointerup', endStick);
    zoneLeft.addEventListener('pointercancel', endStick);
    zoneLeft.addEventListener('lostpointercapture', endStick);

    zoneRight.addEventListener('pointerdown', (e) => {
      if (lookId !== null || !this.isActive()) return;
      lookId = e.pointerId;
      last = { x: e.clientX, y: e.clientY };
      capture(zoneRight, e.pointerId);
    });
    zoneRight.addEventListener('pointermove', (e) => {
      if (e.pointerId !== lookId || !this.isActive()) return;
      this.onLook((e.clientX - last.x) * TOUCH_GAIN, (e.clientY - last.y) * TOUCH_GAIN);
      last = { x: e.clientX, y: e.clientY };
    });
    const endLook = (e) => {
      if (e.pointerId === lookId) lookId = null;
    };
    zoneRight.addEventListener('pointerup', endLook);
    zoneRight.addEventListener('pointercancel', endLook);
    zoneRight.addEventListener('lostpointercapture', endLook);
  }
}

function capture(el, id) {
  try {
    el.setPointerCapture(id);
  } catch {
    /* pointer already gone (very fast tap): events still arrive on the zone */
  }
}

function isEditable(el) {
  return el instanceof HTMLElement && el.matches('input, textarea, select, [contenteditable]');
}

function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}
