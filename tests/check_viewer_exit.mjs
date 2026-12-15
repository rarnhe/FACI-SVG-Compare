// Run against the actual windowed EXE started by check_distribution.py.
import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';

const require = createRequire(resolve(process.env.RUNNER_TEMP, 'cad-browser', 'package.json'));
const {chromium} = require('playwright');
const url = 'http://127.0.0.1:' + process.argv[2] + '/viewer/index.html';
const browser = await chromium.launch({channel: 'chrome', headless: true,
  args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader']});
try {
  const context = await browser.newContext();
  async function load(page, reload = false) {
    const session = page.waitForEvent('websocket', {
      predicate: ws => ws.url().endsWith('/viewer/session'), timeout: 8000,
    });
    await Promise.all([session, reload ? page.reload() : page.goto(url)]);
    await page.waitForFunction(() => document.title === 'floor.v2', null, {timeout: 8000});
  }
  const first = await context.newPage();
  const second = await context.newPage();
  await load(first);
  await load(second);
  await first.close();
  await second.waitForTimeout(1800);
  await load(second, true);
  await second.waitForTimeout(1800);
  assert.ok((await context.request.get(new URL('cad-layout.json', url).href)).ok());
  await second.close();
  // Keep Chrome running until the server stops accepting connections.
  await assert.rejects(async () => {
    for (let i = 0; i < 25; ++i) {
      await new Promise(resolve => setTimeout(resolve, 200));
      await fetch(url, {headers: {Connection: 'close'}, signal: AbortSignal.timeout(2000)});
    }
  }, error => error.cause?.code === 'ECONNREFUSED');
  console.log('PASS: last tab released listener while Chrome stayed open');
} finally {
  await browser.close();
}
