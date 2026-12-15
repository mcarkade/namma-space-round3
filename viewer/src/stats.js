// Frame-time statistics. Always collected (two array writes per frame); only
// displayed with ?debug=1.
const N = 900;

export class FrameStats {
  constructor() {
    this.interval = new Float32Array(N); // ms between frames (what the user feels)
    this.cpu = new Float32Array(N); // ms spent in update + render submission
    this.count = 0;
  }

  push(intervalMs, cpuMs) {
    const i = this.count % N;
    this.interval[i] = intervalMs;
    this.cpu[i] = cpuMs;
    this.count++;
  }

  reset() {
    this.count = 0;
  }

  /** Summary over the last `n` frames. */
  summary(n = 120) {
    const m = Math.min(n, this.count, N);
    if (!m) return { fps: 0, avg: 0, p95: 0, max: 0, cpu: 0, frames: 0 };
    const a = [];
    let cpu = 0;
    for (let k = 1; k <= m; k++) {
      const i = (this.count - k + N) % N;
      a.push(this.interval[i]);
      cpu += this.cpu[i];
    }
    const sorted = [...a].sort((x, y) => x - y);
    const avg = a.reduce((s, v) => s + v, 0) / m;
    return { fps: 1000 / avg, avg, p95: sorted[Math.floor(m * 0.95)] ?? sorted[m - 1], max: sorted[m - 1], cpu: cpu / m, frames: m };
  }
}
