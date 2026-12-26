// Turn the Blender-rendered sky (equirectangular HDR) into Babylon's prefiltered .env lighting file.
// Usage: node tools/make-env.mjs [path/to/sky.hdr]   (needs Playwright, e.g. NODE_PATH=$(npm root -g))   -> public/textures/sky.env
import { createServer } from 'vite';
import { createRequire } from 'node:module';
import { readFileSync, writeFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

// playwright is loaded with require so NODE_PATH works (it is not a project dependency)
const { chromium } = createRequire(import.meta.url)('playwright');
const here = dirname(fileURLToPath(import.meta.url));
const hdr = readFileSync(process.argv[2] || '/tmp/td-blender/sky.hdr');
const server = await createServer({ root: resolve(here, 'env'), logLevel: 'error', server: { port: 5199 } });
await server.listen();
const browser = await chromium.launch({ args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
const page = await browser.newPage();
page.on('console', m => console.log('page:', m.text()));
await page.route('**/sky.hdr', r => r.fulfill({ body: hdr, contentType: 'application/octet-stream' }));
await page.goto('http://localhost:5199/');
await page.waitForFunction(() => window.__env, null, { timeout: 120000 });
const out = resolve(here, '..', 'public', 'textures', 'sky.env');
writeFileSync(out, Buffer.from(await page.evaluate(() => window.__env), 'base64'));
console.log('wrote', out);
await browser.close(); await server.close();
