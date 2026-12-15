// Convert a 3DGS .ply to .spz with Spark's own encoder, so the viewer reads exactly what it writes.
// Usage: node spz.mjs <in.ply> <out.spz> [maxSh] [minX,minY,minZ,maxX,maxY,maxZ]
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { gunzipSync } from "node:zlib";

const here = dirname(fileURLToPath(import.meta.url));
const sparkPath = resolve(here, "../viewer/node_modules/@sparkjsdev/spark/dist/spark.module.js");
const { transcodeSpz } = await import(pathToFileURL(sparkPath).href);

const [input, output, maxSh = "3", clip] = process.argv.slice(2);
if (!input || !output) {
  console.error("Usage: node spz.mjs <in.ply> <out.spz> [maxSh] [minX,minY,minZ,maxX,maxY,maxZ]");
  process.exit(2);
}
const options = {
  inputs: [{ fileBytes: new Uint8Array(readFileSync(input)), pathOrUrl: input }],
  maxSh: Number(maxSh),
  opacityThreshold: 0.02,
  version: 3,
};
if (clip) {
  const v = clip.split(",").map(Number);
  options.clipXyz = { min: v.slice(0, 3), max: v.slice(3, 6) };
}
const { fileBytes, clippedCount } = await transcodeSpz(options);
const header = gunzipSync(fileBytes);
const numSplats = header.readUInt32LE(8);
if (numSplats === 0) {
  throw new Error("Empty SPZ export: no splats survive opacity filtering and clipping. Inspect the trained geometry before publishing.");
}
writeFileSync(output, fileBytes);
console.log(JSON.stringify({ bytes: fileBytes.length, splats: numSplats, clipped: clippedCount }));
