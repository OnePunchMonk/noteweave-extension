/**
 * bake-assets.ts — Pre-decode every PNG under
 * `pixel-lab/webview-ui/public/assets/` into the pixel-array shape the
 * webview's `*Loaded` postMessages expect. Writes a single combined JSON
 * to `pixel-lab/dist/baked-assets.json` so PixelLabPanel can ship it
 * straight to the webview at runtime — no PNG decoding in the extension
 * host process, no per-asset round trips.
 *
 * Run from inside `pixel-lab/webview-ui` so the vendored `tsx` and
 * `pngjs` are resolvable:
 *
 *     cd pixel-lab/webview-ui
 *     npx tsx ../scripts/bake-assets.ts
 *
 * scripts/build-pixel-lab.sh handles that for you.
 */
import * as fs from 'fs';
import * as path from 'path';
import { fileURLToPath } from 'url';

import {
  buildFurnitureCatalog,
} from '../shared/assets/build.ts';
import {
  decodeAllCharacters,
  decodeAllFloors,
  decodeAllFurniture,
  decodeAllWalls,
} from '../shared/assets/loader.ts';

const __filename = fileURLToPath(import.meta.url);
const HERE = path.dirname(__filename);
const LAB_ROOT = path.resolve(HERE, '..');
const ASSETS_DIR = path.join(LAB_ROOT, 'webview-ui', 'public', 'assets');
const OUT_FILE = path.join(LAB_ROOT, 'dist', 'baked-assets.json');

if (!fs.existsSync(ASSETS_DIR)) {
  console.error(`[bake-assets] FATAL: assets dir not found at ${ASSETS_DIR}`);
  process.exit(1);
}

console.log(`[bake-assets] decoding from ${ASSETS_DIR}`);
const t0 = Date.now();

const characters = decodeAllCharacters(ASSETS_DIR);
console.log(`  characters: ${characters.length}`);

const floors = decodeAllFloors(ASSETS_DIR);
console.log(`  floors: ${floors.length}`);

const walls = decodeAllWalls(ASSETS_DIR);
console.log(`  walls: ${walls.length} set(s)`);

const catalog = buildFurnitureCatalog(ASSETS_DIR);
const furnitureSprites = decodeAllFurniture(ASSETS_DIR, catalog);
console.log(`  furniture: ${catalog.length} item(s), ${Object.keys(furnitureSprites).length} sprites`);

// Ship the upstream's pre-authored office layout (21x22 grid, 36 furniture
// items) so the lab opens to a fully-furnished pixel-art office instead of
// bare walls + floor tiles. PixelLabPanel forwards this via `layoutLoaded`.
const layoutPath = path.join(ASSETS_DIR, 'default-layout-1.json');
let defaultLayout: unknown = null;
if (fs.existsSync(layoutPath)) {
  try {
    defaultLayout = JSON.parse(fs.readFileSync(layoutPath, 'utf-8'));
    console.log(`  layout: default-layout-1.json (loaded)`);
  } catch (err) {
    console.warn(`  layout: failed to parse default-layout-1.json: ${err}`);
  }
} else {
  console.warn(`  layout: default-layout-1.json missing — webview will use built-in createDefaultLayout()`);
}

const baked = {
  // Bumped manually when the wire format here changes — PixelLabPanel
  // ignores baked files with a different version (forces a rebuild).
  version: 1,
  bakedAt: new Date().toISOString(),
  characters,    // ships as `characterSpritesLoaded` { characters: [...] }
  floors,        // ships as `floorTilesLoaded`       { sprites: [...] }
  walls,         // ships as `wallTilesLoaded`        { sets: [...] }
  furniture: {
    catalog,     // ships as `furnitureAssetsLoaded`  { catalog, sprites }
    sprites: furnitureSprites,
  },
  layout: defaultLayout, // ships as `layoutLoaded` { layout, wasReset:false }
};

fs.mkdirSync(path.dirname(OUT_FILE), { recursive: true });
const json = JSON.stringify(baked);
fs.writeFileSync(OUT_FILE, json, 'utf-8');
const sizeMB = (Buffer.byteLength(json) / (1024 * 1024)).toFixed(2);
const elapsed = Date.now() - t0;
console.log(`[bake-assets] wrote ${OUT_FILE} (${sizeMB} MB) in ${elapsed}ms`);
