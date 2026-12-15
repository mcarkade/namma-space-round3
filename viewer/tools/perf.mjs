// Frame-time probe in real Chrome. Needs a server running.
//   node tools/perf.mjs <scene> <preset|auto> <gpu: high|low> [lod: 1|0] [seconds=12]
// Loads ?scene=<scene>, starts, applies the preset, walks a looping route and prints frame stats.
import { chromium } from 'playwright';

const [scene = 'test-house', preset = 'auto', gpu = 'high', lod = '1', secs = '12'] = process.argv.slice(2);
const base = process.env.VIEWER_URL ?? 'http://127.0.0.1:5391/';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// gpu=low forces Chrome onto the integrated adapter. Find its LUID in chrome://gpu (e.g. LUID={0,91854}) and
// pass it as IGPU_LUID=0,91854; the GPU string printed below confirms which adapter really rendered.
const args = ['--ignore-gpu-blocklist'];
if (gpu === 'low' && process.env.IGPU_LUID) args.push(`--use-adapter-luid=${process.env.IGPU_LUID}`);
const browser = await chromium.launch({ channel: 'chrome', headless: false, args });
const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
const errs = [];
page.on('pageerror', (e) => errs.push(e.message));
page.on('console', (m) => m.type() === 'error' && errs.push(m.text()));
const t0 = Date.now();
await page.goto(`${base}?scene=${scene}&debug=1&lock=0&power=${gpu === 'low' ? 'low' : 'high'}&lod=${lod}`);
await page.waitForSelector('#start:not([disabled])', { timeout: 300000 });
const loadS = ((Date.now() - t0) / 1000).toFixed(1);
const info = await page.evaluate(() => ({ gpu: __viewer.gpu, splats: __viewer.mesh.numSplats, bar: document.getElementById('bar-text').textContent }));
await page.click('#start');
await sleep(1500);
if (preset !== 'auto') await page.evaluate((p) => __viewer.applyQuality(p, true), preset);
// experiments: TWEAK='{"lodSplatScale":0.15}' assigns onto the SparkRenderer; PIXELRATIO=0.75 overrides the DPR
if (process.env.TWEAK) await page.evaluate((t) => Object.assign(__viewer.spark, JSON.parse(t)), process.env.TWEAK);
if (process.env.PIXELRATIO) await page.evaluate((r) => (__viewer.renderer.setPixelRatio(Number(r)), __viewer.renderer.setSize(innerWidth, innerHeight, false)), process.env.PIXELRATIO);
await sleep(1500);
await page.evaluate(() => __viewer.stats.reset());
const t1 = Date.now();
let i = 0;
while (Date.now() - t1 < Number(secs) * 1000) {
  await page.evaluate((a) => __viewer.setLook(a, 0), (i++ * Math.PI) / 6);
  await page.keyboard.down('KeyW');
  await sleep(700);
  await page.keyboard.up('KeyW');
}
const s = await page.evaluate(() => ({ ...__viewer.stats.summary(900), q: __viewer.quality, dpr: __viewer.renderer.getPixelRatio(), active: __viewer.spark.activeSplats, w: __viewer.renderer.domElement.width, h: __viewer.renderer.domElement.height }));
console.log(
  `${scene} ${gpu === 'low' ? 'iGPU' : 'dGPU'} lod=${lod} quality=${s.q}${preset === 'auto' ? '(auto)' : ''} ${s.w}x${s.h} | ${s.fps.toFixed(0)} fps avg ${s.avg.toFixed(1)} ms p95 ${s.p95.toFixed(1)} max ${s.max.toFixed(0)} cpu ${s.cpu.toFixed(1)} ms | splats ${info.splats} active ${s.active} | load ${loadS}s | ${info.gpu.replace(/ANGLE \(|\)$/g, '').slice(0, 60)}${errs.length ? ' | ERRORS: ' + errs.slice(0, 2).join(' / ') : ''}`,
);
await browser.close();
