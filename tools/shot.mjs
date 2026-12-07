// A headless look at the Consilium page: node tools/shot.mjs steps.json  → tools/shots/<name>.png
// steps.json is a list of {name, js?, mouseJs?, wait?, frames?}. Needs `npm i playwright-core` and Google Chrome.
// Point it at a demo server (CONSILIUM_URL), never at a desk you are working in: steps may click.
import { chromium } from 'playwright-core';
import fs from 'fs';
const plan = JSON.parse(fs.readFileSync(process.argv[2], 'utf8')), out = new URL('./shots/', import.meta.url).pathname;
const url = process.env.CONSILIUM_URL || 'http://127.0.0.1:4791/hud';
fs.mkdirSync(out, {recursive: true});
const browser = await chromium.launch({executablePath: process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true, args: ['--consilium-shot']});
try {
  const page = await browser.newPage({viewport: {width: 1300, height: 820}, deviceScaleFactor: 1});
  const errs = []; page.on('pageerror', e => errs.push(e.message));
  await page.goto(url); await page.waitForTimeout(2500);
  for (const st of plan) {
    if (st.js) await page.evaluate(st.js);
    if (st.mouseJs) { const [x, y] = await page.evaluate(st.mouseJs); await page.mouse.move(x, y, {steps: 12}); }
    for (const [i, ms] of (st.frames || [st.wait || 900]).entries()) { await page.waitForTimeout(ms); await page.screenshot({path: `${out}${st.name}${st.frames ? '-' + i : ''}.png`}); }
  }
  console.log('errors:', JSON.stringify(errs));
} finally { await browser.close(); }
