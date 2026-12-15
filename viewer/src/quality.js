// Quality presets built from the knobs Spark and the renderer expose.
//   dpr        - cap on devicePixelRatio
//   res        - extra render-resolution multiplier. Fill rate is the main cost on integrated GPUs
//                (measured on an Intel UHD: 0.75x was worth +35% fps), and splats are soft anyway
//   maxStdDev  - Gaussian cut-off radius; smaller = fewer shaded pixels per splat
//   lodScale   - multiplier on Spark's LoD splat budget (only affects LoD-enabled scenes)
//   lodRender  - minimum on-screen splat size for LoD; larger skips sub-pixel splats
export const PRESETS = {
  low: { dpr: 1, res: 0.75, maxStdDev: 2.0, lodScale: 0.2, lodRender: 3.0 },
  medium: { dpr: 1.25, res: 1, maxStdDev: Math.sqrt(6), lodScale: 0.6, lodRender: 2.0 },
  high: { dpr: 2, res: 1, maxStdDev: Math.sqrt(8), lodScale: 1.0, lodRender: 1.0 },
};
export const ORDER = ['low', 'medium', 'high'];

/** Canvas pixels per CSS pixel for a preset on this display. */
export function pixelRatio(name) {
  const p = PRESETS[name];
  return Math.min(window.devicePixelRatio || 1, p.dpr) * p.res;
}

/** Pick a first preset from the GPU string, the device class and the core count. */
export function detectPreset(gl) {
  const coarse = matchMedia('(pointer: coarse)').matches;
  if (coarse || /Android|iPhone|iPad|Mobile/i.test(navigator.userAgent)) return 'low';
  let gpu = '';
  try {
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    gpu = String(ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER)).toLowerCase();
  } catch {
    /* unknown GPU */
  }
  if (/swiftshader|llvmpipe|software|basic render/.test(gpu)) return 'low';
  if (/nvidia|geforce|rtx|gtx|radeon rx|radeon pro|apple m\d|apple gpu|arc\(tm\) [ab]\d/.test(gpu)) return 'high';
  if (/iris|arc|radeon.*graphics|vega|apple/.test(gpu)) return 'medium';
  if (/intel|uhd/.test(gpu)) return 'low';
  return (navigator.hardwareConcurrency ?? 4) >= 8 ? 'medium' : 'low';
}

export function describeGpu(gl) {
  try {
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    return String(ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER));
  } catch {
    return 'unknown';
  }
}
