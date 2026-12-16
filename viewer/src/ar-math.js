/**
 * Lining the phone's tracking space up with the model. Both are metres with +Y up (WebXR local-floor and the
 * pipeline's scaled model), so they differ by a turn about Y and a shift:  model = Ry(yaw) * phone + t,
 * with Ry as in three.js Matrix4.makeRotationY.
 */

export const MIN_SPAN = 3;          // m; two marks closer than this give too poor a heading
export const SPAN_TOLERANCE = 0.12; // marks whose spacing differs from the model's by more than this fraction are rejected
export const FLOOR_TOLERANCE = 0.4; // m; allow small height errors without confusing a tabletop or a different landing for the floor

function rotate(yaw, [x, y, z]) {
  const c = Math.cos(yaw), s = Math.sin(yaw);
  return [c * x + s * z, y, -s * x + c * z];
}

export function toModel(T, p) {
  const [x, y, z] = rotate(T.yaw, p);
  return [x + T.t[0], y + T.t[1], z + T.t[2]];
}

export function toPhone(T, p) {
  return rotate(-T.yaw, [p[0] - T.t[0], p[1] - T.t[1], p[2] - T.t[2]]);
}

/**
 * Best yaw and shift from marks [{ model: [x, y, z], phone: [x, y, z] }] (two or more), by least squares in plan.
 * Also returns the plan spans of the marks in both spaces (their ratio is a scale check; the model's scale comes
 * from the tape and is not changed here) and the rms misfit in metres.
 */
export function align(marks) {
  if (marks.length < 2) throw new Error('two marks are needed');
  const n = marks.length;
  const mean = (key, k) => marks.reduce((a, m) => a + m[key][k], 0) / n;
  const mc = [mean('model', 0), mean('model', 1), mean('model', 2)];
  const pc = [mean('phone', 0), mean('phone', 1), mean('phone', 2)];
  let dot = 0, cross = 0, modelSpan = 0, phoneSpan = 0;
  let minOffset = Infinity, maxOffset = -Infinity;
  for (const { model, phone } of marks) {
    const offset = model[1] - phone[1];
    minOffset = Math.min(minOffset, offset);
    maxOffset = Math.max(maxOffset, offset);
    const mx = model[0] - mc[0], mz = model[2] - mc[2];
    const px = phone[0] - pc[0], pz = phone[2] - pc[2];
    dot += px * mx + pz * mz;
    cross += pz * mx - px * mz;
    modelSpan += mx * mx + mz * mz;
    phoneSpan += px * px + pz * pz;
  }
  const yaw = Math.atan2(cross, dot);
  const r = rotate(yaw, pc);
  const T = { yaw, t: [mc[0] - r[0], mc[1] - r[1], mc[2] - r[2]] };
  const misfit = Math.sqrt(marks.reduce((a, { model, phone }) => {
    const q = toModel(T, phone);
    return a + (q[0] - model[0]) ** 2 + (q[2] - model[2]) ** 2;
  }, 0) / n);
  // Span: twice the rms distance from the centre, which for two marks is the distance between them.
  const scale = Math.sqrt(4 / n);
  return { ...T, modelSpan: Math.sqrt(modelSpan) * scale, phoneSpan: Math.sqrt(phoneSpan) * scale,
    heightMismatch: maxOffset - minOffset, misfit };
}

/** Why a pair of marks can't be used, or null. */
export function checkMarks(fit) {
  if (fit.modelSpan < MIN_SPAN) return `The two places are ${fit.modelSpan.toFixed(1)} m apart. Choose places at least ${MIN_SPAN} m apart.`;
  if (fit.heightMismatch > FLOOR_TOLERANCE) return 'The mark heights do not match. Aim at the floor at both places and mark again.';
  const off = Math.abs(fit.phoneSpan / fit.modelSpan - 1);
  if (off > SPAN_TOLERANCE) {
    return `Your marks are ${fit.phoneSpan.toFixed(1)} m apart, but the two places are ${fit.modelSpan.toFixed(1)} m apart on the map. Check the place names and mark again.`;
  }
  return null;
}

/** Keep the heading, move the model so that one known place lands on a fresh mark (drift correction). */
export function shiftTo(T, model, phone) {
  const r = rotate(T.yaw, phone);
  return { ...T, t: [model[0] - r[0], model[1] - r[1], model[2] - r[2]] };
}
