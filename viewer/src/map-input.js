export function bindMapInput(minimap, draw, select, dragPin) {
  const big = minimap.els.big;
  // Zoom like a photo: the wheel (or a trackpad pinch) zooms about the pointer, a drag moves the
  // zoomed map. A drag never counts as a click, so it cannot set a waypoint by accident.
  // Two fingers pinch-zoom about their midpoint and pan with it; the click that ends a pinch is ignored.
  let drag = null;
  const fingers = new Map();
  let pinch = null;
  let pinched = false;
  const spread = () => {
    const [a, b] = [...fingers.values()];
    return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, d: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)) };
  };
  big.addEventListener('wheel', (e) => {
    e.preventDefault();
    minimap.zoomAt(e.clientX, e.clientY, Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0015)));
    draw();
  }, { passive: false });
  big.addEventListener('pointerdown', (e) => {
    if (e.pointerType !== 'touch') fingers.clear();
    else fingers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (fingers.size <= 1) pinched = false;
    if (fingers.size === 2) {
      if (drag?.poi) dragPin(drag.poi, null, 'cancel');
      pinch = spread();
      pinched = true;
      drag = null;
      return;
    }
    if (e.button === 0) drag = { x: e.clientX, y: e.clientY, moved: false,
      poi: dragPin && minimap.pickPoi(e) };
  });
  const lift = (e) => {
    if (drag?.poi && drag.moved) dragPin(drag.poi, e, e.type === 'pointerup' ? 'drop' : 'cancel');
    fingers.delete(e.pointerId);
    if (fingers.size < 2) pinch = null;
  };
  big.addEventListener('pointerup', lift);
  big.addEventListener('pointercancel', lift);
  big.addEventListener('pointermove', (e) => {
    if (fingers.has(e.pointerId)) fingers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pinch && fingers.size === 2) {
      const now = spread();
      minimap.zoomAt(now.x, now.y, now.d / pinch.d);
      minimap.panBy(now.x - pinch.x, now.y - pinch.y);
      pinch = now;
      draw();
      return;
    }
    if (!drag || !(e.buttons & 1)) return;
    if (!drag.moved && Math.hypot(e.clientX - drag.x, e.clientY - drag.y) < 5) return;
    if (!drag.moved) big.setPointerCapture?.(e.pointerId);
    drag.moved = true;
    if (drag.poi) return dragPin(drag.poi, e, 'drag');
    minimap.panBy(e.clientX - drag.x, e.clientY - drag.y);
    drag.x = e.clientX;
    drag.y = e.clientY;
    draw();
  });
  big.addEventListener('mousemove', (e) => big.classList.toggle('pick', Boolean(minimap.pickPoi(e) || minimap.pick(e))));
  big.addEventListener('click', (e) => {
    if (pinched) return;
    if (drag?.moved) return void (drag = null);
    drag = null;
    select(e);
  });
}
