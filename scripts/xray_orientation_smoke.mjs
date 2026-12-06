import {createRequire} from 'node:module';import {fileURLToPath} from 'node:url';import {mkdtempSync,mkdirSync} from 'node:fs';import {tmpdir} from 'node:os';import {join} from 'node:path';import {execFileSync} from 'node:child_process';const require=createRequire('/tmp/a11y/node_modules/');const puppeteer=require('puppeteer-core');
mkdirSync('/private/tmp/factthread-document-shots',{recursive:true});
const fixture=fileURLToPath(new URL('../tests/fixtures/documents/screenshot_text.png',import.meta.url));
const fixtureDir=mkdtempSync(join(tmpdir(),'factthread-ocr-'));
const code = `from PIL import Image
import os,sys
im=Image.open(sys.argv[1]).convert("RGB")
ops={2:Image.Transpose.FLIP_LEFT_RIGHT,3:Image.Transpose.ROTATE_180,4:Image.Transpose.FLIP_TOP_BOTTOM,5:Image.Transpose.TRANSPOSE,6:Image.Transpose.ROTATE_90,7:Image.Transpose.TRANSVERSE,8:Image.Transpose.ROTATE_270}
for n,op in ops.items():
    e=Image.Exif();e[274]=n
    im.transpose(op).save(os.path.join(sys.argv[2],str(n)+".jpg"),quality=95,exif=e)`;
execFileSync(process.env.FACTTHREAD_PYTHON||'python3',['-c',code,fixture,fixtureDir]);
const b=await puppeteer.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true,args:['--no-first-run','--no-default-browser-check']});
try{const p=await b.newPage();await p.setViewport({width:1200,height:900});await p.setRequestInterception(true);p.on('request',r=>{let u=new URL(r.url());if(u.hostname==='127.0.0.1'||u.protocol==='blob:'||u.protocol==='data:')r.continue();else r.abort()});await p.goto('http://127.0.0.1:8244/chat',{waitUntil:'networkidle0'});
async function measure(path){await p.click('#new');await (await p.$('#attachment-file')).uploadFile(path);await p.waitForFunction(()=>document.querySelector('#input').value.length>0||document.querySelector('#attachment-preview .err'),{timeout:30000});const err=await p.$('#attachment-preview .err');if(err)throw Error(await err.evaluate(e=>e.textContent));const ocr=await p.$eval('#input',e=>e.value);await p.click('#send');await p.waitForSelector('.xray-ocr-box',{timeout:30000});await p.$eval('.xray details',e=>e.open=true);const out=await p.evaluate(()=>{let img=document.querySelector('.xray-original-image').getBoundingClientRect(),box=document.querySelector('.xray-ocr-box').getBoundingClientRect();return {rect:[(box.left-img.left)/img.width,(box.top-img.top)/img.height,box.width/img.width,box.height/img.height],aspect:img.width/img.height}});return {ocr,...out};}
const normal=await measure(fixture);
for(const n of [2,3,4,5,6,7,8]) {
 const rotated=await measure(join(fixtureDir,n+'.jpg'));
 if(normal.ocr!==rotated.ocr)throw Error('Orientation '+n+': OCR text differs; comparison inconclusive');
 if(Math.abs(normal.aspect-rotated.aspect)>.01||normal.rect.some((v,i)=>Math.abs(v-rotated.rect[i])>.035))throw Error('Orientation '+n+': image or box position differs');
 console.log('PASS EXIF orientation',n);
}
await p.screenshot({path:'/private/tmp/factthread-document-shots/image-orientation.png',fullPage:true});
console.log('PASS synthetic EXIF orientations 2–8 and OCR bounds');}finally{await b.close()}
