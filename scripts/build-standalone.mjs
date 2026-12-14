// Build the offline viewer. Run from the repository root.
import {readFile,writeFile,mkdir,copyFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import {fileURLToPath} from 'node:url';

const root=fileURLToPath(new URL('../',import.meta.url));
const deps=resolve(process.argv[2]||'.build-deps/node_modules');
const {build}=createRequire(import.meta.url)(resolve(deps,'esbuild'));
const {outputFiles}=await build({
  absWorkingDir:root,entryPoints:['cad_viewer.js'],bundle:true,write:false,
  format:'iife',platform:'browser',target:'es2022',minify:true,legalComments:'inline',
  nodePaths:[deps],supported:{'inline-script':false},
});
const js=outputFiles[0].text;
const license=await readFile(resolve(deps,'three/LICENSE'),'utf8');
const template=await readFile(resolve(root,'index.html'),'utf8');
const map=/<script\s+type="importmap">[\s\S]*?<\/script>/i;
const entry=/<script\s+type="module"\s+src="\.\/cad_viewer\.js"><\/script>/i;
if(!map.test(template)||!entry.test(template)||/<\/script/i.test(js))
  throw Error('Check index.html script tags and inline JS escaping');
const html=template.replace(map,'').replace(entry,()=>`<script type="module">\n/* Three.js\n${license} */\n${js}\n</script>`);
const dest=resolve(root,'dist');
await mkdir(dest,{recursive:true});
await writeFile(resolve(dest,'index.html'),html,'utf8');
await copyFile(resolve(root,'__main__.py'),resolve(dest,'__main__.py'));
console.log('Built dist/index.html and dist/__main__.py');
