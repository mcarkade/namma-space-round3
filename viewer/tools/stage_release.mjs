import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { createReadStream, lstatSync } from 'node:fs';
import {
  copyFile, mkdir, mkdtemp, readFile, readdir, realpath, rename, rm, writeFile,
} from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { PoiStore } from '../src/pois.js';

const viewer = fileURLToPath(new URL('../', import.meta.url));
const repo = 'mcarkade/namma-space';
const usage = 'Usage: node tools/stage_release.mjs --release <tag> --scene <id> --name "<display name>" --out <dir> [--pois-from <tag>] [--skip-views]';
const readJson = async (path) => JSON.parse(await readFile(path, 'utf8'));
const writeJson = (path, value) => writeFile(path, JSON.stringify(value, null, 2) + '\n');
const entryAt = (path) => lstatSync(path, { throwIfNoEntry: false });

function run(command, args, timeout = 600_000) {
  try {
    return execFileSync(command, args, {
      cwd: viewer, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], timeout,
    }).trim();
  } catch (error) {
    const detail = (error.stderr?.trim() || error.stdout?.trim() || error.message)
      .replace(/https:\/\/[^\s"'?]+\?[^\s"']+/g, '[download URL]');
    throw new Error(`${command} failed: ${detail}`);
  }
}

async function sha256(path) {
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest('hex');
}

function releaseAssets(tag) {
  const { assets } = JSON.parse(run('gh', ['release', 'view', '-R', repo, '--json', 'assets', '--', tag]));
  return new Map(assets.map((asset) => [asset.name, asset]));
}

async function downloadVerified(tag, assets, names, dir, hashes) {
  await mkdir(dir);
  const sumFiles = ['SHA256SUMS', 'SHA256SUMS.txt'];
  if (names.includes('pois.json')) sumFiles.push('SHA256SUMS_pois', 'SHA256SUMS_pois.txt');
  const availableSums = sumFiles.filter((name) => assets.has(name));
  if (!availableSums.length) throw new Error(`${tag} is missing a SHA256SUMS asset.`);
  const patterns = [...names, ...availableSums].flatMap((name) => ['--pattern', name]);
  run('gh', ['release', 'download', '-R', repo, '--dir', dir, ...patterns, '--', tag]);

  const checksums = new Map();
  for (const name of availableSums) {
    const path = join(dir, name);
    const digest = assets.get(name).digest;
    if (digest?.startsWith('sha256:') && await sha256(path) !== digest.slice(7)) {
      throw new Error(`SHA-256 mismatch for ${tag}/${name} against GitHub's release digest.`);
    }
    for (const line of (await readFile(path, 'utf8')).split(/\r?\n/)) {
      const match = line.trim().match(/^([a-f0-9]{64})\s+\*?(?:\.\/)?(.+)$/i);
      if (!match || !names.includes(match[2])) continue;
      const [, hash, file] = match;
      const expected = hash.toLowerCase();
      if (checksums.has(file) && checksums.get(file) !== expected) {
        throw new Error(`Conflicting SHA-256 checksums for ${tag}/${file}.`);
      }
      checksums.set(file, expected);
    }
  }
  for (const name of names) {
    const expected = checksums.get(name);
    if (!expected) throw new Error(`Missing SHA-256 checksum for ${tag}/${name}.`);
    const actual = await sha256(join(dir, name));
    if (actual !== expected) {
      throw new Error(`SHA-256 mismatch for ${tag}/${name} (expected ${expected}, got ${actual}).`);
    }
    hashes.push({ release: tag, file: name, sha256: actual });
  }
}

function safeRelativePath(path) {
  return typeof path === 'string' && path.length > 0 && !/[:\\]/.test(path) &&
    path.split('/').every((part) => part && part !== '.' && part !== '..');
}

async function listFiles(dir) {
  const entries = await readdir(dir, { recursive: true, withFileTypes: true });
  for (const entry of entries) {
    if (!entry.isFile() && !entry.isDirectory()) {
      throw new Error(`Expected a regular file or directory at ${join(entry.parentPath, entry.name)}.`);
    }
  }
  return entries.filter((entry) => entry.isFile()).map((entry) => join(entry.parentPath, entry.name));
}

async function extractScene(zip, extracted, sceneDir, id) {
  const windows = process.platform === 'win32';
  const tool = windows ? 'tar.exe' : 'unzip';
  const names = run(tool, windows ? ['-tf', zip] : ['-Z', '-1', zip]).split(/\r?\n/);
  for (const name of names) {
    const path = name.replace(/^\.\//, '').replace(/\/$/, '');
    if (name !== './' && !safeRelativePath(path)) throw new Error(`Unsafe ZIP entry "${name}".`);
  }

  await mkdir(extracted);
  run(tool, windows ? ['-xf', zip, '-C', extracted] : ['-q', zip, '-d', extracted]);
  await listFiles(extracted);
  const entries = await readdir(extracted);
  const wrapped = entries.length === 1 && entries[0] === id;
  await rename(wrapped ? join(extracted, id) : extracted, sceneDir);
}

async function checkManifest(sceneDir) {
  const manifest = await readJson(join(sceneDir, 'manifest.json'));
  if (!Array.isArray(manifest.floors)) throw new Error('manifest.floors must be an array.');
  if (manifest.storeySplats !== undefined && !Array.isArray(manifest.storeySplats)) {
    throw new Error('manifest.storeySplats must be an array when present.');
  }

  const files = [...new Set([manifest.splat, manifest.nav?.file, ...(manifest.storeySplats ?? []),
    ...(manifest.surfaces ?? []).map((p) => p.texture)])];
  for (const file of files) {
    if (!safeRelativePath(file)) throw new Error('The manifest references an invalid scene file path.');
    if (!entryAt(join(sceneDir, file))?.isFile()) throw new Error(`Missing manifest file "${file}".`);
  }
  return { files, floorCount: manifest.floors.length };
}

async function stage({ release, scene, name, out, 'pois-from': poisFrom, 'skip-views': skipViews }) {
  const output = resolve(out);
  const qa = output + '-qa';
  const report = {
    release, scene, name,
    buildCommit: run('git', ['rev-parse', 'HEAD']),
    fileHashes: [],
    checks: {},
  };
  if (entryAt(output)) throw new Error(`Output already exists: ${output}`);
  await mkdir(dirname(output), { recursive: true });
  await mkdir(qa);

  async function check(label, action) {
    try {
      const { detail, result } = await action();
      report.checks[label] = { status: 'pass', detail, result };
      console.log(`PASS ${label}: ${detail}`);
      return result;
    } catch (error) {
      report.checks[label] = { status: 'fail', detail: error.message };
      throw new Error(`${label}: ${error.message}`);
    }
  }

  function skip(label, detail) {
    report.checks[label] = { status: 'skip', detail };
    console.log(`SKIP ${label}: ${detail}`);
  }

  let temp;
  try {
    temp = await mkdtemp(join(await realpath(dirname(output)), '.stage-release-'));
    const zip = `${scene}.zip`;
    const source = join(temp, 'release');
    const poiTag = poisFrom ?? release;
    const poiDir = poiTag === release ? source : join(temp, 'pois-release');
    const hasReleasePois = await check('Release checksums', async () => {
      const assets = releaseAssets(release);
      if (!assets.has(zip)) throw new Error(`${release} has no scene asset named ${zip}.`);
      const poiAssets = poiTag === release ? assets : releaseAssets(poiTag);
      const hasPois = poiAssets.has('pois.json');
      if (poisFrom && !hasPois) throw new Error(`${poiTag} has no pois.json asset.`);

      const files = [zip];
      if (hasPois && poiTag === release) files.push('pois.json');
      await downloadVerified(release, assets, files, source, report.fileHashes);
      if (hasPois && poiTag !== release) {
        await downloadVerified(poiTag, poiAssets, ['pois.json'], poiDir, report.fileHashes);
      }
      return {
        detail: report.fileHashes.map(({ release, file }) => `${release}/${file}`).join(', '),
        result: hasPois,
      };
    });

    const dist = join(temp, 'dist');
    await check('Viewer build', async () => {
      const { build } = await import('vite');
      const { default: config } = await import('../vite.config.js');
      await build({
        ...config, configFile: false, root: viewer, publicDir: false,
        plugins: config.plugins.filter(({ name }) => name !== 'indexed-scenes'),
        build: { ...config.build, outDir: dist, emptyOutDir: false, reportCompressedSize: false },
      });
      return { detail: 'Vite build completed' };
    });

    const scenesDir = join(dist, 'scenes');
    const sceneDir = join(scenesDir, scene);
    await check('Scene staging', async () => {
      await mkdir(scenesDir, { recursive: true });
      await extractScene(join(source, zip), join(temp, 'extracted'), sceneDir, scene);
      if (hasReleasePois) await copyFile(join(poiDir, 'pois.json'), join(sceneDir, 'pois.json'));
      await writeJson(join(scenesDir, 'index.json'), [{ id: scene, name }]);
      return { detail: scene };
    });

    const floorCount = await check('Manifest files', async () => {
      const { floorCount, files } = await checkManifest(sceneDir);
      return { detail: files.join(', '), result: floorCount };
    });

    const poiPath = join(sceneDir, 'pois.json');
    if (entryAt(poiPath)) {
      await check('POIs', async () => {
        const store = new PoiStore(scene, [], () => null);
        store.import(await readFile(poiPath, 'utf8'));
        const pois = store.list();
        for (const poi of pois) {
          if (poi.floor !== null && poi.floor >= floorCount) {
            throw new Error(`POI "${poi.id}" is outside the manifest's floors (floor ${poi.floor}).`);
          }
        }
        return { detail: `${pois.length} valid POIs with unique IDs` };
      });
      await check('Routes', async () => {
        const result = JSON.parse(run(process.execPath, [join(viewer, 'tools/check_routes.mjs'), sceneDir]));
        const { reached, pairs, crossFloorPairs, blockedRoutes } = result;
        return { detail: `${reached}/${pairs} reached, ${crossFloorPairs} across floors, ${blockedRoutes} blocked`, result };
      });
    } else {
      skip('POIs', 'no pois.json in the release scene');
      skip('Routes', 'no POIs to route between');
    }

    if (skipViews) {
      skip('Path views', '--skip-views');
    } else {
      await check('Path views', async () => {
        const tool = join(viewer, '../team/tools/path_views.cjs');
        run(process.execPath, [tool, dist, qa, join(viewer, 'node_modules/playwright'), '0.05', '24']);
        const views = await readJson(join(qa, 'log.json'));
        const failed = views.filter(({ ok }) => !ok).length;
        if (views.length !== 24 || failed) {
          throw new Error(`${views.length}/24 views captured, ${failed} failed teleports.`);
        }
        return { detail: `24 views at near 0.05 m, ${failed} failed teleports` };
      });
    }

    await check('Scene inventory', async () => {
      const entries = await readdir(scenesDir, { withFileTypes: true });
      const index = await readJson(join(scenesDir, 'index.json'));
      if (entries.length !== 2 || !entries.some((entry) => entry.name === scene && entry.isDirectory()) ||
          !entries.some((entry) => entry.name === 'index.json' && entry.isFile()) ||
          !Array.isArray(index) || index.length !== 1 || index[0]?.id !== scene || index[0]?.name !== name) {
        throw new Error(`Unexpected scenes inventory: ${entries.map((entry) => entry.name).join(', ')}.`);
      }
      return { detail: `scenes/${scene}/, scenes/index.json` };
    });
    await rename(dist, output);
    report.output = output;
  } finally {
    try {
      await writeJson(join(qa, 'stage_report.json'), report);
    } finally {
      if (temp) await rm(temp, { recursive: true, force: true });
    }
  }
}

try {
  const { values } = parseArgs({
    options: {
      release: { type: 'string' },
      scene: { type: 'string' },
      name: { type: 'string' },
      out: { type: 'string' },
      'pois-from': { type: 'string' },
      'skip-views': { type: 'boolean' },
      help: { type: 'boolean', short: 'h' },
    },
  });
  if (values.help) {
    console.log(usage);
  } else {
    if (![values.release, values.scene, values.name, values.out].every((value) => value?.trim()) ||
        values['pois-from'] === '') throw new Error(usage);
    if (!/^[\w.-]+$/.test(values.scene) || /^\.{1,2}$/.test(values.scene) ||
        values.scene.endsWith('.') || values.scene.toLowerCase() === 'index.json') {
      throw new Error(`Invalid scene ID "${values.scene}".`);
    }
    await stage(values);
  }
} catch (error) {
  console.error(`FAIL ${error.message}`);
  process.exitCode = 1;
}
