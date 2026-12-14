import {createRequire} from 'node:module';
import {readFile} from 'node:fs/promises';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';

const require=createRequire(resolve(process.env.CAD_BROWSER_DEPS||'.build-deps','package.json'));
const {chromium}=require('playwright');
const browser=await chromium.launch({executablePath:process.env.CHROME_PATH,
  channel:process.env.CHROME_PATH?undefined:'chrome',headless:true,
  args:['--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader']});
try {
  const page=await browser.newPage();
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  const html=await readFile('dist/index.html','utf8');
  await page.route('**/*',route=>{
    const url=new URL(route.request().url());
    if(url.href==='http://127.0.0.1/viewer/index.html')
      return route.fulfill({body:html,contentType:'text/html'});
    if(url.href==='http://127.0.0.1/viewer/cad-layout.json')
      return route.fulfill({json:{workbook:'offline.pptx',layers:[{objects:[]},{objects:[]}]}});
    errors.push(url.href);
    return route.abort();
  });
  await page.goto('http://127.0.0.1/viewer/index.html');
  await page.waitForFunction(()=>document.title==='offline'&&document.querySelectorAll('.cad-layer canvas').length===2,
    null,{timeout:20000});
  assert.deepEqual(errors,[]);
  console.log('PASS: two WebGL views without external script requests');
} finally {
  await browser.close();
}
