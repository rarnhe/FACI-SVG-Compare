// Real Chromium/WebGL regression using a synthetic manifest. No private workbook.
import test from 'node:test';
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {readFile} from 'node:fs/promises';
import {resolve,dirname,extname} from 'node:path';
import {fileURLToPath} from 'node:url';
import {createRequire} from 'node:module';
const root=resolve(dirname(fileURLToPath(import.meta.url)),'..');
const deps=resolve(process.env.CAD_BROWSER_DEPS||root);
const require=createRequire(resolve(deps,'package.json'));
const {chromium}=require('playwright');
const threeRoot=resolve(deps,'node_modules','three');
const emu=9525;
const bounds=(x,y,w,h)=>({x:x*emu,y:y*emu,width:w*emu,height:h*emu});
function shape(name,kind,x,y,w,h,height,outline='#164070') {
  return {name,text:name,type:'shape',shape_kind:kind,bounds_emu:bounds(x,y,w,h),
    rotation_degrees:0,alt_text:{description:height||''},colors:{fill:'#e8d7ac',outline},outline_width_px:3};
}
function objects() {
  return [
    {type:'image',bounds_emu:bounds(0,0,420,240),rotation_degrees:0},
    {...shape('Cube A','rectangle',30,35,70,45,'z=0.5x','#000000'),outline_status:'color'},
    shape('Cube B','rectangle',155,35,70,45,'z=0.5x','#204060'),
    {...shape('Flat A','rectangle',30,135,70,45,'','#000000'),outline_status:'color'},
    {...shape('Flat B','rectangle',155,135,70,45,'','无/透明'),outline_status:'none',alt_text:undefined,
      rotation_degrees:12,outline_width_px:4},
    {...shape('Dot','ellipse',310,100,22,22,'','无/透明'),outline_status:'none'},
  ];
}
const manifest={workbook:'synthetic.xlsx',layers:[{available:true,sheet:'Fab',objects:objects()},
  {available:true,sheet:'Subfab',objects:objects()}],reference_svgs:{}};
const types={'.html':'text/html','.js':'text/javascript','.mjs':'text/javascript','.json':'application/json'};
async function startViewerServer(data) {
  const server=createServer(async(req,res)=>{
    try{
      const url=new URL(req.url,'http://localhost');
      if(url.pathname==='/viewer/cad-layout.json'){
        res.writeHead(200,{'content-type':'application/json'});res.end(JSON.stringify(data));return;
      }
      let path;
      if(url.pathname.startsWith('/three/')) path=resolve(threeRoot,url.pathname.slice('/three/'.length));
      else if(url.pathname.startsWith('/viewer/')) path=resolve(root,url.pathname.slice('/viewer/'.length));
      else {res.writeHead(404);res.end();return;}
      let body=await readFile(path);
      if(path.endsWith('index.html')) body=body.toString().replaceAll('https://unpkg.com/three@0.160.0/','/three/');
      res.writeHead(200,{'content-type':types[extname(path)]||'application/octet-stream'});res.end(body);
    }catch(error){res.writeHead(404);res.end(String(error));}
  });
  await new Promise(ok=>server.listen(0,'127.0.0.1',ok));
  return server;
}

test('Chromium renders every CAD outline and scales octave points around their centers', {timeout:90000}, async()=>{
  const server=await startViewerServer(manifest);
  let browser;
  try{
    browser=await chromium.launch({channel:'chrome',headless:true,args:['--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader']});
    const page=await browser.newPage({viewport:{width:1400,height:950},deviceScaleFactor:1});
    const errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    page.on('console',m=>{if(m.type()==='error' && /CAD layout failed|WebGLProgram/.test(m.text()))errors.push(m.text());});
    await page.goto('http://127.0.0.1:'+server.address().port+'/viewer/index.html');
    await page.waitForFunction(async()=>{
      const {layers}=await import('/viewer/cad_viewer.js');
      return layers.length===2 && layers.every(l=>l.clickable.length===5);
    },null,{timeout:25000});
    // Real wheel input plus capture-phase dispatch assertions. Browser
    // chrome zoom is not controllable through Playwright's page API.
    const state=()=>page.evaluate(async()=>{
      const {layers,userCadZoom}=await import('/viewer/cad_viewer.js');
      return {userCadZoom,dpr:window.devicePixelRatio,render:layers.map(l=>({ratio:l.renderer.getPixelRatio(),width:l.renderer.domElement.width,height:l.renderer.domElement.height,w:l.stage.clientWidth,h:l.stage.clientHeight})),page:Number(document.documentElement.style.zoom||1),zoom:layers.map(l=>l.camera.zoom),
        left:document.getElementById('cad-pane').getBoundingClientRect().width,
        right:document.getElementById('reference-pane').getBoundingClientRect().width};
    });
    const wheel=async(selector,options)=>page.locator(selector).evaluate((el,opts)=>{
      const ev=new WheelEvent('wheel',{bubbles:true,cancelable:true,deltaY:-100,...opts});
      el.dispatchEvent(ev);
      return ev.defaultPrevented;
    },options);
    // Capture only fully settled layout/camera state in a single browser
    // evaluation. Require consecutive animation frames with matching metrics
    // and camera state rather than relying on a fixed sleep or a second RPC.
    const settledState=async(expectedDpr=1,expectedWidth=1400,expectedHeight=950)=>{
      const deadline=Date.now()+15000;
      let last=null;
      do {
        last=await page.evaluate(async({dpr,width,height})=>{
        const viewer=await import('/viewer/cad_viewer.js');
        const {layers}=viewer;
        const snapshot=()=>{
          const page=Number(document.documentElement.style.zoom||1);
          const render=layers.map(l=>({ratio:l.renderer.getPixelRatio(),
            width:l.renderer.domElement.width,height:l.renderer.domElement.height,
            w:l.stage.clientWidth,h:l.stage.clientHeight,
            cameraW:l.camera.right-l.camera.left,cameraH:l.camera.top-l.camera.bottom}));
          return {userCadZoom:viewer.userCadZoom,dpr:window.devicePixelRatio,page,zoom:layers.map(l=>l.camera.zoom),
            render,left:document.getElementById('cad-pane').getBoundingClientRect().width,
            right:document.getElementById('reference-pane').getBoundingClientRect().width,
            viewport:[innerWidth,innerHeight]};
        };
        const ready=s=>s.dpr===dpr&&s.viewport[0]===width&&s.viewport[1]===height&&
          s.render.length===2&&s.render.every(m=>
            // CSSOM serializes zoom to six significant digits (e.g.
            // 1.56831), while the renderer uses the full internal value
            // (1.5683121854901685). Allow only that serialization error;
            // the DPR=1 / CSS zoom=1 baseline still uses a tight tolerance.
            Math.abs(m.ratio-Math.min(2,Math.max(0.1,dpr*s.page)))<=
              (s.page===1?1e-9:5.1e-6*dpr)&&
            Math.abs(m.width-m.w*m.ratio)<1&&Math.abs(m.height-m.h*m.ratio)<1&&
            m.cameraW===m.w&&m.cameraH===m.h)&&s.zoom[0]===s.zoom[1];
        const a=snapshot();
        if(!ready(a)) return {stable:false,snapshot:a};
        await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
        const b=snapshot();
        return {stable:ready(b)&&JSON.stringify(a)===JSON.stringify(b),snapshot:b};
        },{dpr:expectedDpr,width:expectedWidth,height:expectedHeight});
        if(last.stable) return last.snapshot;
        await new Promise(resolve=>setTimeout(resolve,50));
      } while(Date.now()<deadline);
      assert.fail('CAD layout did not settle: '+JSON.stringify(last));
    };
    const before=await settledState();
    assert.equal(await wheel('#fab-stage canvas',{}),true);
    const cadZoom=await state();
    assert.equal(cadZoom.page,1);
    assert.ok(cadZoom.zoom[0]>before.zoom[0]);
    assert.equal(cadZoom.zoom[0],cadZoom.zoom[1]);
    for(const selector of ['#fab-stage canvas','#subfab-stage canvas','#reference-pane']){
      const old=await state();
      assert.equal(await wheel(selector,{buttons:1}),true);
      const after=await state();
      assert.ok(after.page>old.page);
      assert.ok(Math.abs(after.left+after.right+8*after.page-1400)<3,'page still fills viewport');
    }
    for(const selector of ['#fab-stage canvas','#subfab-stage canvas','#reference-pane']){
      const old=await settledState();
      assert.equal(await wheel(selector,{ctrlKey:true,buttons:1}),false);
      const after=await settledState();
      assert.equal(after.page,old.page);
      assert.deepEqual(after.zoom,old.zoom);
    }
    // Restore CSS zoom for pre-existing pixel measurements. Use inverse
    // wheel delta for the same three application zoom steps.
    for(let i=0;i<3;i++) await wheel('#reference-pane',{buttons:1,deltaY:100});
    assert.ok(Math.abs((await state()).page-1)<1e-8);
    // Emulate the combined CSS viewport and physical pixel changes produced
    // by browser zoom. This is not native browser chrome zoom.
    const cdp=await page.context().newCDPSession(page);
    const stable=await settledState();
    for(const [dpr,width,height] of [[1.5,933,633],[0.75,1867,1267],[2,700,475],[1,1400,950]]) {
      await cdp.send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:dpr,mobile:false});
      const resized=await settledState(dpr,width,height);
      assert.ok(Math.abs(resized.userCadZoom-stable.userCadZoom)<1e-9);
      assert.equal(resized.zoom[0],resized.zoom[1]);
      await wheel('#fab-stage canvas',{});
      const enlarged=await settledState(dpr,width,height);
      assert.ok(Math.abs(enlarged.userCadZoom/resized.userCadZoom-1.1)<1e-9);
      assert.equal(enlarged.zoom[0],enlarged.zoom[1]);
      assert.ok(Math.abs(enlarged.zoom[0]/resized.zoom[0]-1.1)<1e-9);
      await wheel('#subfab-stage canvas',{deltaY:100});
      assert.ok(Math.abs((await settledState(dpr,width,height)).userCadZoom-stable.userCadZoom)<1e-8);
    }
    // Large wheel deltas after browser zoom must not collapse the scene.
    const prior=await settledState();
    await wheel('#fab-stage canvas',{deltaY:12000});
    const reduced=await state();
    assert.ok(Math.abs(reduced.userCadZoom/prior.userCadZoom-1/1.1)<1e-9);
    await wheel('#subfab-stage canvas',{deltaY:-12000});
    assert.ok(Math.abs((await state()).userCadZoom-prior.userCadZoom)<1e-9);
    // Restore the original metrics using the same CDP session. Clearing
    // the override can expose the native headless window (e.g. 780x493),
    // and Playwright may skip reapplying an unchanged cached viewport.
    // Keep the explicit original metrics until the browser is closed.
    await cdp.send('Emulation.setDeviceMetricsOverride',{
      width:1400,height:950,deviceScaleFactor:1,mobile:false
    });
    const restored=await settledState();
    // Compare snapshots only after the original layout is truly restored.
    // CSS zoom may leave fractional layout rounding across platforms; check
    // the actual fit scale independently instead of assuming identical pixels.
    assert.ok(Math.abs(restored.userCadZoom-stable.userCadZoom)<1e-8,
      JSON.stringify({stable,restored}));
    assert.equal(restored.zoom[0],restored.zoom[1]);
    for(let i=0;i<2;i++){
      assert.ok(Math.abs(restored.render[i].w-stable.render[i].w)<=1 &&
        Math.abs(restored.render[i].h-stable.render[i].h)<=1,JSON.stringify({stable,restored}));
    }
    // Synthetic manifest has two 420x240 images; fit is shared from Fab.
    const fit=s=>Math.min(s.render[0].w/(420*1.1),s.render[0].h/(240*1.1));
    assert.ok(Math.abs(stable.zoom[0]-fit(stable)*stable.userCadZoom)<1e-8,JSON.stringify(stable));
    assert.ok(Math.abs(restored.zoom[0]-fit(restored)*stable.userCadZoom)<1e-8,JSON.stringify(restored));
    assert.ok(Math.abs(restored.zoom[0]-stable.zoom[0])<=stable.userCadZoom/(240*1.1)+1e-8,
      JSON.stringify({stable,restored}));
    const rendered=await page.evaluate(async()=>{
      const {layers}=await import('/viewer/cad_viewer.js');
      const THREE=await import('three');
      const result=[];
      for(const layer of layers) {
        for(const tilted of [false,true]){
          const t=layer.controls.target;
          layer.camera.position.set(t.x+(tilted?90:0),t.y+(tilted?-150:0),t.z+1200);
          layer.controls.update();
          layer.renderer.render(layer.scene,layer.camera);
          const gl=layer.renderer.getContext(),W=gl.drawingBufferWidth,H=gl.drawingBufferHeight;
          for(const body of layer.clickable) {
            const item=body.userData.cadObject,group=body.parent;
            const edges=[];
            group.traverse(m=>{if(m.userData.isCadOutline) edges.push(m);});
            const foreground=edges[0];
            if(!foreground){result.push({name:item.name,missing:true});continue;}
            const spec=foreground.userData.outlineSegments;
            // Pick a horizontal/top edge (or a circumference segment), project
            // its center, and confirm the actual rendered outline RGB exists.
            const segment=item.shape_kind==='ellipse'?spec[0]:
              spec.filter(s=>Math.abs(s.direction[0])>.99).sort((a,b)=>b.center[2]-a.center[2]||b.center[1]-a.center[1])[0];
            const center=new THREE.Vector3(...segment.center);
            foreground.localToWorld(center);center.project(layer.camera);
            const x=Math.round((center.x+1)*W/2),y=Math.round((center.y+1)*H/2);
            const expectedColor=item.outline_status==='none'?item.colors.fill:item.colors.outline;
            const rgb=expectedColor.slice(1).match(/../g).map(h=>parseInt(h,16));
            let hit=false;
            for(let dy=-4;dy<=4&&!hit;dy++)for(let dx=-4;dx<=4&&!hit;dx++){
              if(x+dx<0||x+dx>=W||y+dy<0||y+dy>=H)continue;
              const p=new Uint8Array(4);gl.readPixels(x+dx,y+dy,1,1,gl.RGBA,gl.UNSIGNED_BYTE,p);
              hit=rgb.every((v,j)=>Math.abs(v-p[j])<=25);
            }
            result.push({name:item.name,tilted,hit,count:foreground.count,meshes:edges.length,
              culled:foreground.frustumCulled,allInstances:spec.length,
              flatGroup:foreground.parent.userData.isFlatRectangleOutline===true,
              outlineWidth:foreground.userData.outlineWidth,
              localZ:segment.center[2],expectedColor:expectedColor.toLowerCase(),
              actualColor:'#'+foreground.material.color.getHexString()});
          }
        }
      }
      return result;
    });
    assert.equal(rendered.length,20);
    for(const r of rendered){
      assert.equal(r.missing,undefined,JSON.stringify(r));
      assert.equal(r.meshes,1,JSON.stringify(r));
      assert.equal(r.actualColor,r.expectedColor,JSON.stringify(r));
      assert.equal(r.count,r.name.startsWith('Cube')?12:r.name.startsWith('Flat')?4:72,JSON.stringify(r));
      assert.equal(r.allInstances,r.count);
      assert.equal(r.culled,false);
      assert.equal(r.hit,true,'Missing rendered outline pixel '+JSON.stringify(r));
      assert.equal(r.flatGroup,r.name.startsWith('Flat'),JSON.stringify(r));
      assert.equal(r.outlineWidth,r.name==='Flat B'?4:3);
      if(r.name.startsWith('Flat')||r.name==='Dot') assert.equal(r.localZ,0.7);
    }
    const markers=await page.evaluate(async()=>{
      const {restyleSvgMarkup}=await import('/viewer/cad_ui.mjs');
      const source='<svg xmlns="http://www.w3.org/2000/svg" width="300" height="180" viewBox="0 0 300 180"><defs><circle id="glyph" r="3" fill="black"/></defs><path id="curve" stroke="black" stroke-width="2" fill="none" d="M20 90 L140 90 L270 90"/><circle id="pt" cx="50" cy="55" r="4" fill="black"/><use id="usePt" href="#glyph" x="130" y="55"/><path id="pathPt" d="M210 50 L215 55 L210 60 L205 55 Z" fill="black"/><g id="axis_1"><circle id="tick" cx="280" cy="55" r="3" fill="black"/></g></svg>';
      function measure(markup){
        const div=document.createElement('div');
        div.style.cssText='position:fixed;top:0;left:0;width:300px;height:180px;z-index:9999';
        div.innerHTML=markup;document.body.append(div);
        const values={};
        for(const id of ['pt','usePt','pathPt','tick']){
          const r=div.querySelector('#'+id).getBoundingClientRect();
          values[id]=[r.width,r.height,r.x+r.width/2,r.y+r.height/2];
        }
        div.remove();return values;
      }
      const original=measure(source);
      const widths=[2,2.5,3,3.5,4];
      const styled=Object.fromEntries(widths.map(lineWidth=>[lineWidth,
        measure(restyleSvgMarkup(source,{color:'#E41A1C',lineWidth},'octave'))]));
      const restored=measure(restyleSvgMarkup(source,{color:'#E41A1C'},'octave'));
      return {original,styled,restored};
    });
    for(const id of ['pt','usePt','pathPt','tick']){
      const before=markers.original[id],reset=markers.restored[id];
      assert.ok(before[0]>0,id);
      for(const width of [2,2.5,3,3.5,4]){
        const after=markers.styled[width][id],factor=id==='tick'?1:width/2;
        assert.ok(Math.abs(after[0]-before[0]*factor)<0.3,JSON.stringify({id,width,before,after}));
        assert.ok(Math.abs(after[1]-before[1]*factor)<0.3,JSON.stringify({id,width,before,after}));
        assert.ok(Math.abs(after[2]-before[2])<0.3 && Math.abs(after[3]-before[3])<0.3,'Point moved: '+id);
      }
      assert.deepEqual(reset,before);
    }
    assert.deepEqual(errors,[]);
  }finally{
    await browser?.close();
    await new Promise(ok=>server.close(ok));
  }
});


test('Chromium preserves XLSX anchor aspect, rotated corners, text and square projection with mismatched PNG pixels', {timeout:90000}, async()=>{
  const png=[
    'iVBORw0KGgoAAAANSUhEUgAAAFQAAAAgCAIAAAADushBAAAAQ0lEQVR4nO3PIQEAIADAMKB/UxQCTwzEvgT/3OcO1fod8FPzquZVzauaVzWval7VvKp5VfOq5lXNq5pXNa9qXtW86gElBwMRsCVbqQAAAABJRU5ErkJggg==',
    'iVBORw0KGgoAAAANSUhEUgAAACgAAAA8CAIAAACb22+3AAAAOklEQVR4nO3NIQEAMAgAsPP+TVEIPB0wmK3AIqvfhX+yisVisVgsFovFYrFYLBaLxWKxWCwWi8XipQGgZgNJgo88eAAAAABJRU5ErkJggg==',
  ];
  const anchorSizes=[[420,240],[280,200]];
  const data={workbook:'aspect-mismatch.xlsx',reference_svgs:{},
    layers:anchorSizes.map(([w,h],i)=>({
      available:true,sheet:i?'Subfab':'Fab',
      objects:[
        {type:'image',bounds_emu:bounds(0,0,w,h),rotation_degrees:0,
          image_url:'data:image/png;base64,'+png[i]},
        {...shape('Label','textbox',10,10,240,180,''),rotation_degrees:0,
          colors:{fill:'无/透明',outline:'无/透明'},outline_status:'none'},
        shape('Square','rectangle',30,35,40,40,''),
        {...shape('Rotated','rectangle',100,35,80,30,''),rotation_degrees:32},
        shape('Cube','rectangle',30,110,70,50,'z=0.5x'),
        shape('Inside','ellipse',55,125,12,12,''),
        {...shape('Partial','ellipse',94,125,12,8,''),rotation_degrees:30},
        {...shape('Outside','ellipse',220,125,18,8,''),rotation_degrees:45},
      ],
    }))};
  const fixture=await startXlsxGeometryFixture();
  let browser;
  try {
    browser=await chromium.launch({channel:'chrome',headless:true,args:['--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader']});
    const page=await browser.newPage({viewport:{width:1400,height:950},deviceScaleFactor:1});
    const errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    page.on('console',m=>{if(m.type()==='error'&&/CAD layout failed|embedded picture could not|WebGLProgram/.test(m.text())) errors.push(m.text());});
    await page.route('https://unpkg.com/three@0.160.0/**',async route=>{
      const rel=new URL(route.request().url()).pathname.split('/three@0.160.0/')[1];
      await route.fulfill({body:await readFile(resolve(threeRoot,rel)),contentType:'text/javascript',
        headers:{'access-control-allow-origin':'*'}});
    });
    // Verify real workbook/HTTP extraction separately from browser transport.
    // Use the exact returned PNG bytes for the browser raster load; no
    // synthetic replacement or bypass of the production image handler.
    for(let i=0;i<2;i++){
      const url=fixture.base+'/viewer/cad-image/'+i+'/0';
      const response=await page.request.get(url);
      assert.equal(response.status(),200,'embedded picture HTTP '+i);
      assert.match(response.headers()['content-type'],/^image\/png/);
      const bytes=await response.body();
      assert.deepEqual(bytes,Buffer.from(png[i],'base64'),'embedded XLSX PNG bytes '+i);
      await page.route(url,route=>route.fulfill({status:200,contentType:'image/png',body:bytes}));
    }
    await page.goto(fixture.base+'/viewer/index.html');
    const waitForWorkbookScene=async()=>{
      const deadline=Date.now()+25000;
      do {
        const ready=await page.evaluate(async()=>{
          const {layers}=await import('/viewer/cad_viewer.js');
          return layers.length===2 && layers.every(l=>l.clickable.length===6 && l.hoverable.length===7 &&
            l.scene.children.some(g=>g.renderOrder===0 && g.children.some(m=>m.material?.map?.image?.width)));
        });
        if(ready) return;
        await new Promise(resolve=>setTimeout(resolve,50));
      } while(Date.now()<deadline);
      assert.fail('Workbook raster and shapes did not initialize');
    };
    await waitForWorkbookScene();
    assert.equal(await page.locator('#scene-list-trigger').textContent(),'★');
    assert.equal(await page.locator('#scene-save-trigger').textContent(),'☆');
    assert.equal(await page.locator('#scene-tree-header span').count(),0);
    assert.equal(await page.locator('#scene-save-dialog h2').count(),0);
    const toolbarBounds=await page.locator('#cad-toolbar').boundingBox();
    const cadPaneBounds=await page.locator('#cad-pane').boundingBox();
    assert.ok(toolbarBounds.width<cadPaneBounds.width-100,
      JSON.stringify({toolbarBounds,cadPaneBounds}));
    let workbookNavigations=0;
    page.on('framenavigated',frame=>{if(frame===page.mainFrame()) workbookNavigations++;});
    const measured=await page.evaluate(async()=>{
      const {layers}=await import('/viewer/cad_viewer.js');
      const THREE=await import('three');
      return layers.map(layer=>{
        const raster=layer.scene.children.find(g=>g.renderOrder===0 && g.children.some(m=>m.material?.map))?.children.find(m=>m.material?.map);
        const target=layer.controls.target;
        layer.camera.position.set(target.x,target.y,target.z+1200);
        layer.controls.update();
        layer.renderer.render(layer.scene,layer.camera);
        const rect=layer.renderer.domElement.getBoundingClientRect();
        const viewport=layer.renderer.getSize(new THREE.Vector2());
        const project=(p,width,height)=>{
          const q=p.clone().project(layer.camera);
          return [q.x*width/2,q.y*height/2];
        };
        const shapes=layer.hoverable.map(mesh=>{
          const item=mesh.userData.cadObject;
          const {width,height,depth}=mesh.geometry.parameters;
          mesh.geometry.computeBoundingBox();
          const localSize=mesh.geometry.boundingBox.getSize(new THREE.Vector3()).toArray();
          const ellipseAxes=item.shape_kind==='ellipse'?
            [[localSize[0]/2,0,0],[0,localSize[1]/2,0]].map(p=>mesh.localToWorld(new THREE.Vector3(...p)).toArray()):null;
          const center=mesh.getWorldPosition(new THREE.Vector3());
          const text=mesh.parent.children.find(m=>m.userData.isTextboxText);
          const corners=width&&height?[
            [-width/2,height/2],[width/2,height/2],
            [width/2,-height/2],[-width/2,-height/2],
          ].map(([x,y])=>mesh.localToWorld(new THREE.Vector3(x,y,0))):[];
          return {name:item.name,source:item.geometry_source,
            horizontalSource:item.horizontal_geometry?.source,
            horizontalCalibration:item.horizontal_geometry?.calibration_factor,
            verticalSource:item.vertical_geometry?.source,calibration:item.vertical_geometry?.calibration_factor,
            width,height,depth,localSize,ellipseAxes,center:center.toArray(),
            fill:'#'+mesh.material.color.getHexString(),opacity:mesh.material.opacity,
            corners:corners.map(p=>p.toArray()),
            screen:corners.map(p=>project(p,viewport.x,viewport.y)),
            cssScreen:corners.map(p=>project(p,rect.width,rect.height)),
            text:text?{width:text.geometry.parameters.width,height:text.geometry.parameters.height}:null};
        });
        return {sx:layer.scaleX,sy:layer.scaleY,zoom:layer.camera.zoom,
          viewport:[viewport.x,viewport.y],cssViewport:[rect.width,rect.height],
          raster:raster?{w:raster.geometry.parameters.width,h:raster.geometry.parameters.height,
            native:[raster.material.map.image.width,raster.material.map.image.height],
            center:raster.getWorldPosition(new THREE.Vector3()).toArray()}:null,shapes};
      });
    });
    function near(actual,expected,context){
      assert.ok(Number.isFinite(actual)&&Math.abs(actual-expected)<1e-5,
        context+': '+actual+' != '+expected);
    }
    assert.equal(measured.length,2);
    near(measured[0].zoom,measured[1].zoom,'linked camera zoom');
    for(let i=0;i<2;i++){
      const m=measured[i], [w,h]=anchorSizes[i],s=420/w;
      near(m.sx,s,'scaleX');near(m.sy,s,'scaleY');
      assert.ok(m.raster,'decoded background must be drawn: '+JSON.stringify({layer:i,errors}));
      assert.deepEqual(m.raster.native,i?[40,60]:[84,32]);
      assert.notEqual(m.raster.native[0]/m.raster.native[1],w/h);
      near(m.raster.w,w*s,'background width');near(m.raster.h,h*s,'background height');
      near(m.raster.center[0],w*s/2,'background center X');
      near(m.raster.center[1],-h*s/2,'background center Y');
      for(const actual of m.shapes){
        const item=data.layers[i].objects.find(o=>o.name===actual.name), b=item.bounds_emu;
        assert.equal(actual.source,'xfrm','real XLSX transform must be selected');
        assert.equal(actual.verticalSource,'normalized_row_anchor','Y must use picture dual-anchor normalization');
        near(actual.calibration,i?0.8:1.25,'independent sheet Y calibration');
        assert.equal(actual.horizontalSource,'normalized_column_anchor',
          'X must use cumulative column anchors and picture dual-anchor normalization');
        near(actual.horizontalCalibration,i?0.8:1.25,'independent sheet X calibration');
        const width=b.width/emu,height=b.height/emu, cx=(b.x/emu+width/2)*s,cy=-(b.y/emu+height/2)*s;
        near(actual.center[0],cx,actual.name+' center X');
        near(actual.center[1],cy,actual.name+' center Y');
        assert.equal(actual.fill,'#e8d7ac',actual.name);
        near(actual.opacity,actual.name==='Cube'?0.93:actual.name==='Label'?1:0.68,actual.name+' original opacity');
        if(item.shape_kind==='ellipse'){
          // Test actual vertex bounds, not CircleGeometry's constructor
          // parameters (unit disk). Verify rotated major/minor endpoints too.
          near(actual.localSize[0],width*s,actual.name+' ellipse width');
          near(actual.localSize[1],height*s,actual.name+' ellipse height');
          const angle=-item.rotation_degrees*Math.PI/180;
          near(actual.ellipseAxes[0][0],cx+width*s/2*Math.cos(angle),actual.name+' major X');
          near(actual.ellipseAxes[0][1],cy+width*s/2*Math.sin(angle),actual.name+' major Y');
          near(actual.ellipseAxes[1][0],cx-height*s/2*Math.sin(angle),actual.name+' minor X');
          near(actual.ellipseAxes[1][1],cy+height*s/2*Math.cos(angle),actual.name+' minor Y');
          const z={Inside:35,Partial:17.5,Outside:0}[actual.name]*s+1.5;
          near(actual.center[2],z,actual.name+' elevation');
          continue;
        }
        near(actual.width,width*s,actual.name+' width');
        near(actual.height,height*s,actual.name+' height');
        const angle=-item.rotation_degrees*Math.PI/180;
        const raw=[[-width/2,height/2],[width/2,height/2],[width/2,-height/2],[-width/2,-height/2]];
        for(let j=0;j<4;j++){
          const [x,y]=raw[j],p=actual.corners[j];
          near(p[0],cx+s*(x*Math.cos(angle)-y*Math.sin(angle)),actual.name+' rotated X');
          near(p[1],cy+s*(x*Math.sin(angle)+y*Math.cos(angle)),actual.name+' rotated Y');
        }
        const edge=(a,b)=>Math.hypot(actual.screen[a][0]-actual.screen[b][0],actual.screen[a][1]-actual.screen[b][1]);
        // WebGL's logical viewport is integer-sized; the CSS box can be
        // fractional. The actual orthographic geometry must be exact, while
        // CSS presentation may differ by the viewport's subpixel rounding.
        near(edge(0,1)/edge(1,2),width/height,actual.name+' screen aspect');
        const cssEdge=(a,b)=>Math.hypot(actual.cssScreen[a][0]-actual.cssScreen[b][0],actual.cssScreen[a][1]-actual.cssScreen[b][1]);
        const factors=m.cssViewport.map((size,j)=>size/m.viewport[j]);
        const distortion=Math.max(...factors)/Math.min(...factors);
        const relativeAspect=(cssEdge(0,1)/cssEdge(1,2))/(width/height);
        assert.ok(relativeAspect>=1/distortion-1e-5&&relativeAspect<=distortion+1e-5,
          actual.name+' CSS aspect exceeds measured viewport rounding');
        assert.ok(m.cssViewport.every((size,j)=>Math.abs(size-m.viewport[j])<=1),
          'CSS vs WebGL viewport differs by more than one pixel');
        if(actual.name==='Cube') near(actual.depth,35*s,'cuboid height');
        if(actual.name==='Label'){
          assert.ok(actual.text,'textbox text texture exists');
          near(actual.text.width,width*s,'textbox texture plane width');
          near(actual.text.height,height*s,'textbox texture plane height');
        }
      }
    }
    // The actual texture must grow with CAD zoom, not merely DPR. Its
    // mesh/world coordinates and normalized text layout must stay fixed.
    const textureState=async()=>page.evaluate(async()=>{
      const {layers}=await import('/viewer/cad_viewer.js');
      return layers.map(layer=>{
        const text=layer.hoverable.find(m=>m.userData.cadObject.name==='Label').parent.children.find(m=>m.userData.isTextboxText);
        const map=text.material.map,canvas=map.image;
        const data=canvas.getContext('2d').getImageData(0,0,canvas.width,canvas.height).data;
        let x0=canvas.width,y0=canvas.height,x1=-1,y1=-1;
        for(let y=0;y<canvas.height;y++)for(let x=0;x<canvas.width;x++){
          if(data[(y*canvas.width+x)*4+3]>128){x0=Math.min(x0,x);y0=Math.min(y0,y);x1=Math.max(x1,x);y1=Math.max(y1,y);}
        }
        return {zoom:layer.camera.zoom,id:map.uuid,dimensions:[canvas.width,canvas.height],
          ink:[x0/canvas.width,y0/canvas.height,(x1+1)/canvas.width,(y1+1)/canvas.height],
          geometry:text.geometry.uuid,position:text.parent.position.toArray()};
      });
    });
    const settleTexture=async predicate=>{
      const until=Date.now()+10000;
      while(Date.now()<until){
        const state=await textureState();
        if(predicate(state))return state;
        await new Promise(r=>setTimeout(r,80));
      }
      assert.fail('Adaptive textbox texture did not settle');
    };
    // Wait for initial fit texture update before comparing.
    await new Promise(r=>setTimeout(r,250));
    const low=await textureState();
    await page.evaluate(async()=>{
      const {layers}=await import('/viewer/cad_viewer.js');
      window.__oldTextboxDisposed=0;
      for(const layer of layers){
        const text=layer.hoverable.find(m=>m.userData.cadObject.name==='Label').parent.children.find(m=>m.userData.isTextboxText);
        const oldMap=text.material.map;
        const dispose=oldMap.dispose.bind(oldMap);
        oldMap.dispose=()=>{window.__oldTextboxDisposed++;dispose();};
      }
      layers[0].camera.zoom*=4;
      layers[0].camera.updateProjectionMatrix();
      layers[0].controls.update();
    });
    const high=await settleTexture(state=>state.every((t,i)=>t.dimensions[0]>low[i].dimensions[0]&&t.dimensions[1]>low[i].dimensions[1]));
    assert.equal(await page.evaluate(()=>window.__oldTextboxDisposed),2);
    for(let i=0;i<2;i++){
      assert.equal(high[i].geometry,low[i].geometry);
      assert.deepEqual(high[i].position,low[i].position);
      assert.ok(high[i].dimensions[0]*high[i].dimensions[1]<=4194304);
      assert.ok(high[i].ink.every((v,j)=>Math.abs(v-low[i].ink[j])<0.025),
        JSON.stringify({low:low[i],high:high[i]}));
    }
    await page.evaluate(async zoom=>{
      const {layers}=await import('/viewer/cad_viewer.js');
      layers[0].camera.zoom=zoom;
      layers[0].camera.updateProjectionMatrix();
      layers[0].controls.update();
    },low[0].zoom);
    await settleTexture(state=>state.every((t,i)=>t.dimensions[0]<high[i].dimensions[0]));
    // Exercise actual picking, catalog HTTP, date/axis menus and paired SVG
    // images, not just a synthetic catalog result. Distinct visible text
    // and object names prove that searches use DrawingML text.
    const fetched=[];
    page.on('request',req=>{const u=new URL(req.url());
      if(u.pathname.startsWith('/viewer/assets/BODYv2/')) fetched.push(decodeURIComponent(u.pathname));});
    async function clickShape(i,name,button='right'){
      const pos=await page.evaluate(async({i,name})=>{
        const {layers}=await import('/viewer/cad_viewer.js');
        const THREE=await import('three');
        const l=layers[i],mesh=l.hoverable.find(m=>m.userData.cadObject.name===name);
        const t=l.controls.target;
        l.camera.position.set(t.x,t.y,t.z+1200);l.controls.update();
        l.scene.updateMatrixWorld(true);l.camera.updateMatrixWorld();
        const p=mesh.getWorldPosition(new THREE.Vector3()).project(l.camera);
        const r=l.renderer.domElement.getBoundingClientRect();
        return {x:r.left+(p.x+1)*r.width/2,y:r.top+(1-p.y)*r.height/2};
      },{i,name});
      await page.mouse.click(pos.x,pos.y,{button});
    }
    async function choose(i,name,dates,date,axis,label,count,alreadySelected=false){
      const stage=page.locator(i?'#subfab-stage':'#fab-stage');
      const menu=stage.locator('.cad-context-menu');
      await clickShape(i,name);
      await menu.locator('button').first().waitFor({state:'visible'});
      const formatDate=t=>t.slice(0,4)+'/'+t.slice(4,6)+'/'+t.slice(6,8)+' '+t.slice(8,10)+':'+t.slice(10,12)+':'+t.slice(12,14);
      assert.deepEqual(await menu.locator('button span:first-child').allTextContents(),dates.map(formatDate),name);
      assert.deepEqual(await menu.locator('button[data-timestamp]').evaluateAll(els=>els.map(e=>e.dataset.timestamp)),dates);
      await menu.getByRole('menuitem',{name:new RegExp(formatDate(date))}).click();
      const axisItem=stage.locator('.cad-submenu').getByRole('menuitemcheckbox',{name:axis,exact:true});
      assert.equal(await axisItem.getAttribute('aria-checked'),String(alreadySelected));
      await axisItem.click();
      if(label) {
        await page.waitForFunction(({label,count})=>
          document.querySelectorAll('#psd-overlays img').length===count &&
          document.querySelectorAll('#octave-overlays img').length===count &&
          document.getElementById('reference-log').textContent.includes(label),{label,count});
      } else {
        await page.waitForFunction(({count})=>
          document.querySelectorAll('#psd-overlays img').length===count &&
          document.querySelectorAll('#octave-overlays img').length===count,{count});
      }
      assert.equal(await axisItem.getAttribute('aria-checked'),String(!alreadySelected));
      const expectedNote=name==='Inside'?'第一条说明':name==='Partial'?'局部测点':'';
      const panels=await stage.evaluate(el=>{
        const p=el.querySelector('.cad-submenu'),d=el.querySelector('.cad-axis-description');
        const a=p.getBoundingClientRect(),b=d.getBoundingClientRect(),r=el.getBoundingClientRect();
        const m=el.querySelector('.cad-context-menu').getBoundingClientRect();
        return {hidden:d.hidden,same:d.hidden||Math.abs(a.height-b.height)<1,
          adjacent:d.hidden||b.left>=a.right-1,
          inside:a.left>=r.left-1&&a.right<=r.right+1&&a.top>=r.top-1&&a.bottom<=r.bottom+1&&
            (d.hidden||b.right<=r.right+1),
          side: a.left>=m.right-1||a.right<=m.left+1,
          white:getComputedStyle(d).backgroundColor,text:d.textContent};
      });
      assert.deepEqual(panels,{hidden:!expectedNote,same:true,adjacent:true,inside:true,side:true,white:'rgb(255, 255, 255)',text:expectedNote});
      await page.keyboard.press('Escape');
      await menu.waitFor({state:'hidden'});
    }
    await choose(0,'Inside',['20260704101627','20260706101627'],'20260704101627','X','BODYv2_Sheet1_R_Cube_+X_2026/07/04_10:16:27',1);
    await choose(0,'Partial',['20260704101627','20260706101627'],'20260706101627','Z','BODYv2_Sheet1_R_Cube_+Z_2026/07/06_10:16:27',2);
    // Catalog is entirely read-only. A missing B row produces no
    // description panel; obsolete B rows are preserved on disk.
    const beforeSync=await (await page.request.get(fixture.base+'/viewer/cad-layout.json')).json();
    const outsideIndex=beforeSync.layers[0].objects.findIndex(o=>o.name==='Outside');
    const route=fixture.base+'/viewer/cad-svg-catalog/0/'+outsideIndex;
    const beforeDisk=await (await page.request.get(fixture.base+'/test-workbook-disk')).json();
    const emptySidecar=await (await page.request.get(fixture.base+'/test-scene-disk')).json();
    assert.deepEqual(emptySidecar,{exists:false,name:'geometry.json',document:null},
      'opening the scene list must not create the workbook sidecar');
    const catalog=await page.request.get(route);
    assert.equal(catalog.status(),200);
    assert.deepEqual((await catalog.json()).time_descriptions,{});
    assert.equal((await page.request.post(route)).status(),405);
    await choose(0,'Outside',['20260705101627'],'20260705101627','Y','BODYv2_Sheet1_+Y_2026/07/05_10:16:27',3);
    // The sheet is absent from the selection identity. Selecting the same
    // test pair through Subfab toggles the existing shared overlay off.
    await choose(1,'Partial',['20260704101627','20260706101627'],'20260706101627','Z',null,2,true);
    // The same compact key is already selected from Fab, so Subfab toggles it off.
    const unchanged=await (await page.request.get(fixture.base+'/viewer/cad-layout.json')).json();
    assert.match(unchanged.layers[0].objects[outsideIndex].alt_text.description,/20250101000000-过期/);
    assert.deepEqual(await (await page.request.get(fixture.base+'/test-workbook-disk')).json(),beforeDisk);
    for(const [label,date,axis] of [['R_Cube','20260704101627','X'],['R_Cube','20260706101627','Z'],['BODYv2','20260705101627','Y']])
      for(const suffix of ['PSD','1-3-Octave'])
        assert.ok(fetched.includes('/viewer/assets/BODYv2/'+label+'_'+date+'_+'+axis+'_'+suffix+'.svg'));
    assert.equal(fetched.length,6,'only six distinct immutable SVG sources');
    const legend=page.locator('.reference-log-line').first();
    const menu=page.locator('#legend-context-menu');
    const legendAppearance=await page.locator('#reference-log').evaluate(el=>{
      const style=getComputedStyle(el);
      return {background:style.backgroundColor,border:style.borderTopColor,
        splitter:getComputedStyle(document.getElementById('reference-splitter')).backgroundColor};
    });
    assert.equal(legendAppearance.background,'rgba(0, 0, 0, 0)');
    assert.equal(legendAppearance.border,legendAppearance.splitter);
    assert.equal(legendAppearance.splitter,'rgb(196, 209, 218)');
    assert.deepEqual(await page.locator('.reference-log-line').evaluateAll(els=>els.map(el=>getComputedStyle(el).color)),
      ['rgb(228, 26, 28)','rgb(214, 168, 0)']);
    const markup=()=>page.locator('#psd-overlays img').first().evaluate(async el=>await (await fetch(el.src)).text());
    const initial=await markup();
    assert.ok(initial.includes('#E41A1C'));
    assert.match(initial,/stroke-width:\s*2/);
    assert.match(initial,/stroke-dasharray:\s*none/);
    await legend.click({button:'right'});
    await menu.getByRole('menuitem',{name:'线色 ›'}).click();
    assert.equal(await menu.locator('[aria-checked="true"]').textContent(),'红色');
    assert.equal(await menu.getByRole('menuitemradio').last().textContent(),'初始颜色');
    const fit=await menu.locator('.legend-menu-secondary').evaluate(el=>{
      const a=el.getBoundingClientRect(),b=document.getElementById('reference-pane').getBoundingClientRect();
      return a.left>=b.left-1&&a.top>=b.top-1&&a.right<=b.right+1&&a.bottom<=b.bottom+1;
    });
    assert.equal(fit,true);
    await menu.getByRole('menuitemradio',{name:'初始颜色',exact:true}).click();
    await menu.waitFor({state:'hidden'});
    assert.equal(await legend.evaluate(el=>getComputedStyle(el).color),'rgb(255, 255, 255)');
    assert.ok((await markup()).includes('#123456'));
    await legend.click({button:'right'});
    await menu.getByRole('menuitem',{name:'线型 ›'}).click();
    assert.equal(await menu.locator('[aria-checked="true"]').textContent(),'实线');
    await menu.getByRole('menuitemradio',{name:'初始线型',exact:true}).click();
    await menu.waitFor({state:'hidden'});
    assert.doesNotMatch(await markup(),/stroke-dasharray:\s*none/);
    await legend.click({button:'right'});
    await menu.getByRole('menuitem',{name:'线宽 ›'}).click();
    assert.equal(await menu.locator('[aria-checked="true"]').textContent(),'2');
    await menu.getByRole('menuitemradio',{name:'3',exact:true}).click();
    await menu.waitFor({state:'hidden'});
    assert.match(await markup(),/stroke-width:\s*3/);
    await legend.click({button:'right'});
    await menu.getByRole('menuitem',{name:'线宽 ›'}).click();
    await menu.getByRole('menuitemradio',{name:'初始线宽',exact:true}).click();
    await menu.waitFor({state:'hidden'});
    const restored=await markup();
    assert.ok(restored.includes('stroke="#123456"'));
    assert.doesNotMatch(restored,/stroke-width:\s*3/);
    await legend.click({button:'right'});
    const downloads=[];
    const onDownload=d=>downloads.push(d);
    page.on('download',onDownload);
    await menu.getByRole('menuitem',{name:'下载数据',exact:true}).click();
    for(let i=0;i<100&&downloads.length<2;i++) await new Promise(r=>setTimeout(r,100));
    page.off('download',onDownload);
    assert.deepEqual(downloads.map(d=>d.suggestedFilename()),[
      'R_Cube_20260704101627_+X_PSD.csv','R_Cube_20260704101528_+X_Time.csv']);
    for(const d of downloads) assert.equal(await d.failure(),null);
    await legend.click({button:'right'});
    await menu.getByRole('menuitem',{name:'关闭',exact:true}).click();
    assert.equal(await page.locator('#psd-overlays img').count(),1);
    assert.equal(await page.locator('#octave-overlays img').count(),1);

    // Save a complete named scene: selected PSD/Octave pairs, their styles,
    // CSV companions, and the shared CAD camera in picture-relative space.
    const sceneLegend=page.locator('.reference-log-line').first();
    async function setSceneStyle(menuName,choice) {
      await sceneLegend.click({button:'right'});
      await menu.getByRole('menuitem',{name:menuName+' ›'}).click();
      await menu.getByRole('menuitemradio',{name:choice,exact:true}).click();
      await menu.waitFor({state:'hidden'});
    }
    await setSceneStyle('线色','紫色');
    await setSceneStyle('线型','虚线');
    await setSceneStyle('线宽','3');
    const beforeRename=await sceneLegend.evaluate(el=>({
      key:el.dataset.legend,color:getComputedStyle(el).color,font:getComputedStyle(el).font,
    }));
    const beforeRenameMarkup=await markup();
    await sceneLegend.click({button:'right'});
    assert.deepEqual(await menu.locator('.legend-menu-primary button').allTextContents(),
      ['关闭','下载数据','重命名','线色 ›','线型 ›','线宽 ›']);
    await menu.getByRole('menuitem',{name:'重命名',exact:true}).click();
    const renameInput=sceneLegend.getByRole('textbox',{name:'重命名图例'});
    await renameInput.fill('不保存的名称');
    await renameInput.press('Escape');
    assert.equal(await sceneLegend.textContent(),'BODYv2_Sheet1_+Y_2026/07/05_10:16:27');
    await sceneLegend.click({button:'right'});
    await menu.getByRole('menuitem',{name:'重命名',exact:true}).click();
    await renameInput.fill('自定义振动曲线');
    await renameInput.press('Enter');
    assert.equal(await sceneLegend.textContent(),'自定义振动曲线');
    assert.deepEqual(await sceneLegend.evaluate(el=>({
      key:el.dataset.legend,color:getComputedStyle(el).color,font:getComputedStyle(el).font,
    })),beforeRename);
    assert.equal(await markup(),beforeRenameMarkup);
    const setSceneCamera=async()=>page.evaluate(async()=>{
      const {layers}=await import('/viewer/cad_viewer.js');
      const layer=layers[0],target=layer.controls.target;
      target.set(42,-31,4);
      layer.camera.position.set(42+620,-31+340,4+1380);
      layer.camera.up.set(0,1,0);
      layer.camera.lookAt(target);
      layer.renderer.domElement.dispatchEvent(new WheelEvent('wheel',{
        bubbles:true,cancelable:true,deltaY:-80,
      }));
    });
    const cameraState=async()=>page.evaluate(async()=>{
      const viewer=await import('/viewer/cad_viewer.js'),layer=viewer.layers[0];
      return {position:layer.camera.position.toArray(),target:layer.controls.target.toArray(),
        quaternion:layer.camera.quaternion.toArray(),up:layer.camera.up.toArray(),zoom:viewer.userCadZoom};
    });
    await setSceneCamera();
    const expectedCamera=await cameraState();
    await page.locator('#scene-save-trigger').click();
    const sceneInput=page.locator('#scene-name-input');
    assert.equal(await page.locator('#scene-save-dialog h2').count(),0);
    assert.equal(await page.locator('#scene-save-dialog').getAttribute('aria-label'),'保存场景');
    assert.equal(await sceneInput.getAttribute('placeholder'),'设置待保存场景名');
    await sceneInput.press('Enter'); // Empty placeholder text must not create a scene.
    assert.equal((await (await page.request.get(fixture.base+'/viewer/scenes.json')).json()).scenes.length,0);
    await sceneInput.fill('现场巡检');
    await sceneInput.press('Enter');
    await page.waitForFunction(async()=>{
      const data=await (await fetch('./scenes.json',{cache:'no-store'})).json();
      return data.scenes.some(scene=>scene.name==='现场巡检');
    });
    await page.locator('#scene-save-backdrop').waitFor({state:'hidden'});
    let savedStore=await (await page.request.get(fixture.base+'/viewer/scenes.json')).json();
    assert.equal(savedStore.filename,'geometry.json');
    assert.equal(savedStore.scenes[0].overlays[0].downloadFiles.length,0,
      'CSV companions are resolved from the selected key without being persisted');
    assert.ok(savedStore.scenes[0].overlays[0].files.psd.endsWith(
      'BODYv2_20260705101627_+Y_PSD.svg'));
    assert.ok(savedStore.scenes[0].overlays[0].files.octave.endsWith(
      'BODYv2_20260705101627_+Y_1-3-Octave.svg'));
    assert.equal(savedStore.scenes[0].overlays[0].label,
      '自定义振动曲线',
      'the custom display label is independent of the resource key');
    const originalScene=savedStore.scenes[0];
    assert.ok(originalScene.created_at);
    assert.ok(originalScene.updated_at);

    // Saving a second scene and then reusing the first name updates the first
    // scene in place instead of appending a duplicate.
    await page.locator('#scene-save-trigger').click();
    await sceneInput.fill('另一个场景');
    await sceneInput.press('Enter');
    await page.locator('#scene-save-backdrop').waitFor({state:'hidden'});
    await page.waitForFunction(async()=>{
      const data=await (await fetch('./scenes.json',{cache:'no-store'})).json();
      return data.scenes.length===2;
    });
    const twoScenes=await (await page.request.get(fixture.base+'/viewer/scenes.json')).json();
    const secondScene=twoScenes.scenes.find(item=>item.name==='另一个场景');
    assert.ok(secondScene);

    await page.locator('#scene-save-trigger').click();
    await sceneInput.fill(' 现场巡检 ');
    await sceneInput.press('Enter');
    await page.locator('#scene-save-backdrop').waitFor({state:'hidden'});
    await page.waitForFunction(async()=>{
      const data=await (await fetch('./scenes.json',{cache:'no-store'})).json();
      return data.scenes.length===2 &&
        data.scenes.some(scene=>scene.name==='现场巡检' && scene.updated_at);
    });
    savedStore=await (await page.request.get(fixture.base+'/viewer/scenes.json')).json();
    assert.equal(savedStore.scenes.length,2);
    const updatedScene=savedStore.scenes.find(item=>item.name==='现场巡检');
    assert.equal(updatedScene.id,originalScene.id);
    assert.equal(updatedScene.created_at,originalScene.created_at);
    assert.ok(updatedScene.updated_at);
    assert.equal(savedStore.scenes.find(item=>item.name==='另一个场景').id,secondScene.id);

    const sidecarDisk=await (await page.request.get(fixture.base+'/test-scene-disk')).json();
    assert.equal(sidecarDisk.exists,true);
    assert.equal(sidecarDisk.name,'geometry.json');
    assert.deepEqual(Object.keys(sidecarDisk.document),['scenes']);
    assert.equal(sidecarDisk.document.scenes.length,2);
    const savedScene=sidecarDisk.document.scenes.find(item=>item.name==='现场巡检');
    assert.ok(!('version' in sidecarDisk.document));
    assert.ok(!('workbook' in savedScene));
    assert.ok(savedScene.updated_at);
    assert.equal(savedScene.updated_at,updatedScene.updated_at);
    assert.equal(savedScene.overlays.length,1);
    assert.deepEqual(savedScene.overlays[0].style,
      {color:'#984EA3',lineWidth:3,lineStyle:'8 5'});
    for(const overlay of savedScene.overlays) {
      assert.deepEqual(Object.keys(overlay),['key','label','style']);
      const identity=JSON.parse(overlay.key);
      assert.ok(!('sheet' in identity));
      assert.ok(!('target_kind' in identity));
      assert.ok(!('identifier' in identity));
      assert.ok(!/FAB|SUBFAB|rectangle|ellipse|\.svg/i.test(overlay.key));
      assert.ok(!('updated_at' in overlay));
    }
    const outsideSaved=savedScene.overlays[0];
    assert.deepEqual(JSON.parse(outsideSaved.key),{
      folder:'BODYv2',match:'BODYv2',timestamp:'20260705101627',axis:'Y',
    });
    assert.equal(outsideSaved.label,'自定义振动曲线');
    assert.equal(savedScene.view.space,'picture-bounds-normalized-v1');
    assert.ok(savedScene.view.target.some(value=>Math.abs(value)>0));
    assert.equal(await page.locator('#scene-list-trigger').textContent(),'★');

    // Change the live camera and remove one pair; selecting the tree item
    // must reconstruct the previous view and all paired, recolored overlays.
    await page.evaluate(async()=>{
      const {layers}=await import('/viewer/cad_viewer.js'),layer=layers[0];
      layer.controls.target.set(-300,220,0);
      layer.camera.position.set(-300,-180,1800);
      layer.camera.lookAt(layer.controls.target);
      layer.controls.update();
    });
    await sceneLegend.click({button:'right'});
    await menu.getByRole('menuitem',{name:'关闭',exact:true}).click();
    assert.equal(await page.locator('#psd-overlays img').count(),0);
    await page.locator('#scene-list-trigger').click();
    const treeWindow=page.locator('#scene-tree-window');
    await treeWindow.waitFor({state:'visible'});
    const paneBounds=await page.locator('#cad-pane').boundingBox();
    const headerBounds=await page.locator('#scene-tree-header').boundingBox();
    await page.mouse.move(headerBounds.x+headerBounds.width/2,headerBounds.y+headerBounds.height/2);
    await page.mouse.down();
    await page.mouse.move(paneBounds.x+paneBounds.width+180,paneBounds.y+paneBounds.height+180,{steps:4});
    await page.mouse.up();
    const movedTree=await treeWindow.boundingBox();
    assert.ok(movedTree.x>=paneBounds.x-1 && movedTree.y>=paneBounds.y-1 &&
      movedTree.x+movedTree.width<=paneBounds.x+paneBounds.width+1 &&
      movedTree.y+movedTree.height<=paneBounds.y+paneBounds.height+1,
      JSON.stringify({paneBounds,movedTree}));
    await treeWindow.getByRole('treeitem',{name:'现场巡检'}).click();
    await page.waitForFunction(()=>document.querySelectorAll('#psd-overlays img').length===1 &&
      document.getElementById('cad-operation-label').textContent==='现场巡检');
    const restoredCamera=await cameraState();
    for(const key of ['position','target','quaternion','up'])
      for(let i=0;i<expectedCamera[key].length;i++)
        near(restoredCamera[key][i],expectedCamera[key][i],'restored camera '+key+'['+i+']');
    near(restoredCamera.zoom,expectedCamera.zoom,'restored relative CAD zoom');
    assert.equal(await page.locator('.reference-log-line').first().evaluate(el=>getComputedStyle(el).color),
      'rgb(152, 78, 163)');
    assert.equal(await page.locator('.reference-log-line').first().textContent(),
      '自定义振动曲线',
      'restoration uses the saved custom legend label');
    const restoredSceneMarkup=await markup();
    assert.ok(restoredSceneMarkup.includes('#984EA3'));
    assert.match(restoredSceneMarkup,/stroke-width:\s*3/);
    assert.match(restoredSceneMarkup,/stroke-dasharray:\s*24 15/);

    // Closing via Legend and the CAD menu share the same selection key.
    const stage=page.locator('#fab-stage');
    await clickShape(0,'Inside');
    const dateButtons=stage.locator('.cad-context-menu button');
    // Put the primary menu in a roomy position to test exact row alignment,
    // independently of the edge-clamping checks in choose().
    await stage.locator('.cad-context-menu').evaluate(el=>{
      el.style.left='12px';el.style.top='12px';
    });
    const aligned=()=>stage.evaluate(el=>{
      const selected=el.querySelector('.cad-context-menu [aria-expanded="true"]');
      const first=el.querySelector('.cad-submenu button');
      const a=selected.getBoundingClientRect(),b=first.getBoundingClientRect();
      const primary=el.querySelector('.cad-context-menu').getBoundingClientRect();
      const pane=el.querySelector('.cad-submenu').getBoundingClientRect();
      return {delta:Math.abs(a.top+a.height/2-b.top-b.height/2),right:pane.left>=primary.right-1,top:pane.top};
    });
    await dateButtons.nth(1).click();
    const secondAlignment=await aligned();
    assert.ok(secondAlignment.delta<=1 && secondAlignment.right,JSON.stringify(secondAlignment));
    assert.equal(await stage.locator('.cad-axis-description').textContent(),'第二条说明，设备运行期间持续观察振动变化并记录各方向测量数据，确认设备状态及现场测试条件，随后复核测点编号、设备负载、运行工况、环境温度和测量仪器设置，并记录复测时间与现场人员的观察结果。');
    const longPanel=await stage.locator('.cad-axis-description').evaluate(el=>{
      const probe=el.cloneNode(true);
      Object.assign(probe.style,{width:'150px',visibility:'hidden',pointerEvents:'none'});
      el.parentElement.append(probe);
      const needsExpansion=probe.scrollHeight>probe.clientHeight||probe.scrollWidth>probe.clientWidth;
      probe.remove();
      return {w:el.offsetWidth,h:el.offsetHeight,scroll:el.scrollHeight,client:el.clientHeight,needsExpansion};
    });
    await dateButtons.first().click();
    const firstAlignment=await aligned();
    assert.ok(firstAlignment.delta<=1 && firstAlignment.right,JSON.stringify(firstAlignment));
    assert.ok(secondAlignment.top>firstAlignment.top,'submenu must follow the selected date row');
    assert.equal(await stage.locator('.cad-axis-description').textContent(),'第一条说明');
    const shortPanel=await stage.locator('.cad-axis-description').evaluate(el=>({w:el.offsetWidth,h:el.offsetHeight}));
    assert.equal(shortPanel.w,150,'short description minimum width');
    assert.ok(longPanel.needsExpansion,'fixture must overflow at 150px on this browser');
    assert.ok(longPanel.w>shortPanel.w,JSON.stringify({longPanel,shortPanel}));
    assert.equal(longPanel.h,shortPanel.h);
    assert.equal(shortPanel.h,await stage.locator('.cad-submenu').evaluate(el=>el.offsetHeight));
    assert.ok(longPanel.scroll<=longPanel.client,JSON.stringify(longPanel));
    assert.equal(await stage.locator('.cad-submenu').evaluate(el=>el.offsetWidth),32);
    const compact=await stage.locator('.cad-context-menu').evaluate(el=>({
      gap:parseFloat(getComputedStyle(el.querySelector('button')).gap),
      arrow:el.querySelector('.cad-menu-arrow').textContent
    }));
    assert.deepEqual(compact,{gap:3,arrow:'>'});
    const rowMetrics=await stage.evaluate(el=>{
      const rows=[...el.querySelectorAll('.cad-context-menu button,.cad-submenu button')];
      return rows.map(row=>({font:getComputedStyle(row).fontSize,line:getComputedStyle(row).lineHeight,
        height:row.getBoundingClientRect().height,family:getComputedStyle(row).fontFamily}));
    });
    assert.ok(rowMetrics.length>=5);
    for(const metrics of rowMetrics) assert.deepEqual(metrics,rowMetrics[0]);
    assert.equal(rowMetrics[0].font,'13px');
    assert.equal(rowMetrics[0].height,28);
    const toggle=stage.locator('.cad-submenu').getByRole('menuitemcheckbox',{name:'X',exact:true});
    assert.equal(await toggle.getAttribute('aria-checked'),'false');
    await toggle.click();
    await page.waitForFunction(()=>document.querySelectorAll('#psd-overlays img').length===2);
    assert.equal(await toggle.getAttribute('aria-checked'),'true');
    assert.equal(await page.locator('#cad-operation-label').textContent(),'滚轮缩放·右键拖动平移·左键拖动旋转',
      'adding a legend item exits the saved-scene label');
    await toggle.click();
    assert.equal(await toggle.getAttribute('aria-checked'),'false');
    assert.equal(await page.locator('#cad-operation-label').textContent(),'滚轮缩放·右键拖动平移·左键拖动旋转',
      'removing a legend item restores the mouse-operation hint');
    assert.equal(await page.locator('#psd-overlays img').count(),1);
    assert.equal(await page.locator('#octave-overlays img').count(),1);
    await page.keyboard.press('Escape');
    assert.equal(await stage.locator('.cad-axis-description').isVisible(),false);
    // Read-only SVG browsing must not reload the browser or erase
    // its selected overlays. Wait through an actual completed status poll.
    await page.waitForResponse(res=>res.url().endsWith('/viewer/workbook-status.json')&&res.ok(),{timeout:10000});
    assert.equal(workbookNavigations,0,'read-only browsing must not reload the page');
    assert.equal(await page.locator('#psd-overlays img').count(),1);
    assert.deepEqual(await (await page.request.get(fixture.base+'/test-workbook-disk')).json(),beforeDisk);
    const editUrl=fixture.base+'/test-workbook-edit';
    const oldManifest=await (await page.request.get(fixture.base+'/viewer/cad-layout.json')).json();
    const beforeView=await page.evaluate(async()=>{
      const {layers,userCadZoom}=await import('/viewer/cad_viewer.js');
      const layer=layers[0];
      layer.controls.target.x+=23;
      layer.controls.target.y-=17;
      layer.camera.position.x+=23;
      layer.camera.position.y-=17;
      layer.camera.zoom*=1.35;
      layer.camera.updateProjectionMatrix();
      layer.controls.update();
      const overlays=[...document.querySelectorAll('#psd-overlays img,#octave-overlays img')];
      return {
        zoom:layer.camera.zoom,userCadZoom,
        position:layer.camera.position.toArray(),
        target:layer.controls.target.toArray(),
        quaternion:layer.camera.quaternion.toArray(),
        psd:[...document.querySelectorAll('#psd-overlays img')].map(el=>el.src),
        octave:[...document.querySelectorAll('#octave-overlays img')].map(el=>el.src),
        legend:[...document.querySelectorAll('.reference-log-line')].map(el=>el.textContent),
        split:getComputedStyle(document.getElementById('reference-frames')).gridTemplateRows,
        paneWidth:document.getElementById('reference-pane').getBoundingClientRect().width,
        leftSvgWidth:document.getElementById('psd-reference').style.width,
        overlayCount:overlays.length,
      };
    });
    const waitForIncremental=async predicate=>{
      const deadline=Date.now()+15000;
      while(Date.now()<deadline) {
        // page.evaluate runs in the viewer's main world; waitForFunction uses
        // an isolated utility world and would import a second module instance.
        if(await page.evaluate(predicate)) {
          assert.equal(workbookNavigations,0,'XLSX changes must not navigate/reload the page');
          return;
        }
        await new Promise(resolve=>setTimeout(resolve,100));
      }
      assert.fail('Incremental XLSX update was not applied before timeout');
    };
    await page.evaluate(()=>{window.__incrementalUpdateObserved=false;});
    await page.request.post(editUrl+'?action=rename');
    await waitForIncremental(async()=>{
      const {layers}=await import('/viewer/cad_viewer.js');
      return layers[0].objects.some(o=>o.name==='OutsideUpdated');
    });
    const updated=await (await page.request.get(fixture.base+'/viewer/cad-layout.json')).json();
    assert.equal(updated.generation,oldManifest.generation+1);
    assert.equal(updated.content_revision,oldManifest.content_revision+1);
    const afterGeometry=await page.evaluate(async()=>{
      const {layers,userCadZoom}=await import('/viewer/cad_viewer.js');
      const layer=layers[0],item=layer.objects.find(o=>o.name==='OutsideUpdated');
      const mesh=layer.hoverable.find(candidate=>candidate.userData.cadObject?.name==='OutsideUpdated');
      return {zoom:layer.camera.zoom,userCadZoom,position:layer.camera.position.toArray(),
        target:layer.controls.target.toArray(),quaternion:layer.camera.quaternion.toArray(),
        objectFound:!!item,objectNames:layer.objects.map(o=>o.name),
        meshFound:!!mesh,x:item?.bounds_emu?.x??null,clickable:layer.clickable.length,hoverable:layer.hoverable.length,
        psd:[...document.querySelectorAll('#psd-overlays img')].map(el=>el.src),
        octave:[...document.querySelectorAll('#octave-overlays img')].map(el=>el.src),
        legend:[...document.querySelectorAll('.reference-log-line')].map(el=>el.textContent),
        split:getComputedStyle(document.getElementById('reference-frames')).gridTemplateRows,
        paneWidth:document.getElementById('reference-pane').getBoundingClientRect().width,
        leftSvgWidth:document.getElementById('psd-reference').style.width};
    });
    assert.ok(Math.abs(afterGeometry.zoom-beforeView.zoom)<1e-10,'CAD zoom preserved');
    assert.deepEqual(afterGeometry.position,beforeView.position,'CAD camera position preserved');
    assert.deepEqual(afterGeometry.target,beforeView.target,'CAD pan target preserved');
    assert.deepEqual(afterGeometry.quaternion,beforeView.quaternion,'CAD rotation preserved');
    assert.ok(afterGeometry.objectFound,JSON.stringify(afterGeometry.objectNames));
    assert.ok(afterGeometry.meshFound,'updated XLSX shape must have a live WebGL picking mesh');
    assert.equal(afterGeometry.x,updated.layers[0].objects.find(o=>o.name==='OutsideUpdated').bounds_emu.x);
    assert.notEqual(afterGeometry.x,oldManifest.layers[0].objects[outsideIndex].bounds_emu.x,
      'geometry edit must update the live shape position');
    assert.equal(afterGeometry.clickable,6);
    assert.equal(afterGeometry.hoverable,7);
    assert.deepEqual(afterGeometry.psd,beforeView.psd,'PSD overlays and colored curves preserved');
    assert.deepEqual(afterGeometry.octave,beforeView.octave,'octave overlays and curves preserved');
    assert.deepEqual(afterGeometry.legend,beforeView.legend,'legend selections preserved');
    assert.equal(afterGeometry.split,beforeView.split,'right pane split preserved');
    assert.equal(afterGeometry.paneWidth,beforeView.paneWidth,'reference pane width preserved');
    assert.equal(afterGeometry.leftSvgWidth,beforeView.leftSvgWidth,'left SVG zoom preserved');

    // A description-only XLSX edit is patched into the same live scene.
    const meshBeforeNotes=await page.evaluate(async()=>{
      const {layers}=await import('/viewer/cad_viewer.js');
      window.__meshBeforeNotes=layers[0].hoverable[0];
      return layers[0].hoverable[0]!==undefined;
    });
    assert.equal(meshBeforeNotes,true);
    await page.request.post(editUrl+'?action=notes');
    await waitForIncremental(async()=>{
      const {layers}=await import('/viewer/cad_viewer.js');
      return layers[0].objects.some(o=>o.time_descriptions?.['20260704101627']==='外部更新的说明');
    });
    const noted=await (await page.request.get(fixture.base+'/viewer/cad-layout.json')).json();
    assert.equal(noted.generation,updated.generation);
    assert.equal(noted.content_revision,updated.content_revision+1);
    assert.equal(await page.evaluate(async()=>{
      const {layers}=await import('/viewer/cad_viewer.js');
      return layers[0].hoverable[0]===window.__meshBeforeNotes;
    }),true,'description-only updates do not rebuild the CAD scene');
    assert.equal(await page.evaluate(async()=> (await import('/viewer/cad_viewer.js')).layers[0].camera.zoom),beforeView.zoom);
    assert.equal(await page.locator('#psd-overlays img').count(),1);
    const beforeCorrupt=workbookNavigations;
    await page.request.post(editUrl+'?action=corrupt');
    await page.locator('#workbook-reload-warning').waitFor({state:'visible',timeout:10000});
    assert.equal(workbookNavigations,beforeCorrupt);
    const fallback=await (await page.request.get(fixture.base+'/viewer/cad-layout.json')).json();
    assert.equal(fallback.content_revision,noted.content_revision);
    assert.deepEqual(fallback.layers,noted.layers);
    await page.request.post(editUrl+'?action=restore');
    await page.locator('#workbook-reload-warning').waitFor({state:'hidden',timeout:10000});
    assert.equal(workbookNavigations,beforeCorrupt,'restoring identical content must not reload');
    assert.deepEqual(errors,[]);
  }finally{
    await browser?.close();
    if(fixture.child.exitCode===null){
      const exited=once(fixture.child,'exit');fixture.child.kill();await exited;
    }
  }
});


async function startXlsxGeometryFixture(){
  const child=spawn(process.env.PYTHON||'python',['-u',resolve(root,'tests','xlsx_geometry_browser_fixture.py')],
    {cwd:root,stdio:['ignore','pipe','pipe'],windowsHide:true});
  let output='',errors='';
  child.stderr.on('data',data=>errors+=data);
  try{
    const port=await new Promise((ok,bad)=>{
      const timer=setTimeout(()=>bad(new Error('XLSX fixture startup timeout: '+errors)),25000);
      child.on('error',e=>{clearTimeout(timer);bad(e);});
      child.on('exit',code=>{clearTimeout(timer);bad(new Error('XLSX fixture exited '+code+': '+errors));});
      child.stdout.on('data',data=>{
        output+=data;
        const match=/GEOMETRY_PORT=(\d+)/.exec(output);
        if(match){clearTimeout(timer);ok(Number(match[1]));}
      });
    });
    return {child,base:'http://127.0.0.1:'+port};
  }catch(error){child.kill();throw error;}
}
