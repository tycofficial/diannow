import {mkdir,readFile,writeFile} from 'node:fs/promises';
import {Script} from 'node:vm';

const source=await readFile('wifi/index.html','utf8');
const {build}=JSON.parse(await readFile('wifi/version.json','utf8'));
if(!Number.isInteger(build)||!source.includes('const VIEWER_BUILD='+build+';'))throw Error('Viewer build mismatch');
for(const match of source.matchAll(/<script>([\s\S]*?)<\/script>/g))new Script(match[1]);
const entry=source.replace(/(\bsrc=")\.\/([a-z-]+\.js(?:\?v=[\d.]+)?)"/g,'$1./wifi/$2"')
                  .replace('href="./glass.css?', 'href="./wifi/glass.css?')
                  .replace("new URL('version.json',location.href)","new URL('./wifi/version.json',location.href)");
// v23 forcibly reloads a live desktop whenever the numeric 'build' increases.
// The root release manifest uses a version string, just as the new page uses
// its own numeric manifest for backward-compatible updates when idle.
const manifest=JSON.stringify({build:String(build),entry:'./',schema:2})+'\n';
await mkdir('docs/wifi',{recursive:true});
const wallpapers=['phone','tablet-portrait','tablet-landscape'].map(layout=>'wallpaper-'+layout+'.webp');
for(const name of new Set(['index.html','version.json','host-directory.json','glass.css','glass.js','window-scene.js',...wallpapers,...Array.from(source.matchAll(/<script src="\.\/([a-z-]+\.js)(?:\?v=[\d.]+)?"/g),m=>m[1])])){
 const content=await readFile('wifi/'+name);
 await writeFile('docs/wifi/'+name,content);
}
for(const prefix of ['','docs/']){
 await writeFile(prefix+'index.html',entry);
 await writeFile(prefix+'version.json',manifest);
}
