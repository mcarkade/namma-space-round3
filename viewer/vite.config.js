import { defineConfig } from 'vite';
import { copyFile, cp, mkdir, readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const notices = {
  name: 'viewer-licences',
  apply: 'build',
  async generateBundle() {
    const read = file => readFile(new URL(file, import.meta.url), 'utf8');
    const source = [
      'three.js', await read('./node_modules/three/LICENSE'),
      'Spark', await read('./node_modules/@sparkjsdev/spark/LICENSE'),
      'uqr 0.1.3', await read('./node_modules/uqr/LICENSE'),
      'fflate 0.8.2 (included in Spark)', await read('./fflate-LICENSE.txt'),
      'Vite module preload helper', await read('./node_modules/vite/LICENSE.md'),
    ].join('\n\n');
    this.emitFile({ type: 'asset', fileName: 'third-party.txt', source });
  },
};

// The capture workstation can have other local scenes in public/. The static
// demo only ships scenes listed in its index.
const indexedScenes = {
  name: 'indexed-scenes',
  apply: 'build',
  async writeBundle({ dir }) {
    const src = fileURLToPath(new URL('./public/scenes/', import.meta.url));
    const index = join(src, 'index.json');
    const scenes = JSON.parse(await readFile(index, 'utf8'));
    const output = join(dir, 'scenes');
    const ids = new Set(scenes.map(({ id }) => id));
    for (const id of ids) {
      if (typeof id !== 'string' || !/^[\w.-]+$/.test(id) || id === '.' || id === '..') {
        throw new Error('Invalid scene ID in scenes/index.json');
      }
    }
    await mkdir(output, { recursive: true });
    await Promise.all([copyFile(index, join(output, 'index.json')),
      ...[...ids].map((id) => cp(join(src, id), join(output, id), { recursive: true }))]);
  },
};

// base './' keeps asset and scene URLs relative, so the build works from any
// static host or sub-path (e.g. GitHub Pages /repo/).
export default defineConfig({
  base: './',
  plugins: [indexedScenes, notices],
  build: {
    target: 'es2022',
    chunkSizeWarningLimit: 4000, // Spark embeds its WASM + workers
    copyPublicDir: false,
    rollupOptions: {
      input: Object.fromEntries(['index', 'plan'].map((name) => [name, fileURLToPath(new URL(`./${name}.html`, import.meta.url))])),
    },
  },
  server: { host: '127.0.0.1' },
  preview: { host: '127.0.0.1' },
});
