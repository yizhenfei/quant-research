// Reload a page target and capture every network response body.
import { CDP, attachToPage } from './cdp.mjs';
import fs from 'node:fs';
import path from 'node:path';

const [targetId, url, outDir, settleArg] = process.argv.slice(2);
const settleMs = Number(settleArg || 8000);
fs.mkdirSync(outDir, { recursive: true });

const b = await CDP.attachBrowser();
const p = await attachToPage(b, targetId);
await p.send('Network.enable', { maxTotalBufferSize: 200 * 1024 * 1024, maxResourceBufferSize: 100 * 1024 * 1024 });
await p.send('Page.enable');

const reqs = new Map();
b.on('Network.requestWillBeSent', (params) => {
  reqs.set(params.requestId, { ...(reqs.get(params.requestId)||{}), url: params.request.url, method: params.request.method, type: params.type, ts: params.timestamp });
});
b.on('Network.responseReceived', (params) => {
  const r = reqs.get(params.requestId) || {};
  reqs.set(params.requestId, { ...r, status: params.response.status, mimeType: params.response.mimeType, fromDiskCache: params.response.fromDiskCache });
});
b.on('Network.loadingFinished', (params) => {
  const r = reqs.get(params.requestId);
  if (r) { r.encodedDataLength = params.encodedDataLength; r.finished = true; }
});
const navs = [];
b.on('Page.frameNavigated', (params) => { if (!params.frame.parentId) navs.push(params.frame.url); });

// navigate (force full reload of the given URL)
await p.send('Page.navigate', { url });
await new Promise(r => setTimeout(r, settleMs));

// try to wait until no in-flight requests for 3s
for (let i = 0; i < 40; i++) {
  await new Promise(r => setTimeout(r, 1500));
  const inflight = [...reqs.values()].filter(r => r.url && !r.finished).length;
  if (inflight === 0) break;
}
await new Promise(r => setTimeout(r, 2000));

const items = [...reqs.entries()];
const index = [];
let n = 0;
for (const [requestId, r] of items) {
  if (!r.url) continue;
  const rec = { requestId, url: r.url, method: r.method, status: r.status, mimeType: r.mimeType, size: r.encodedDataLength, file: null, error: null };
  const isStatic = /\.(js|css|png|jpg|jpeg|gif|svg|woff2?|ttf|ico)(\?|$)/i.test(r.url);
  if (!isStatic && r.status && r.status < 400 && !r.url.startsWith('data:')) {
    try {
      const body = await p.send('Network.getResponseBody', { requestId });
      const ext = (r.mimeType||'').includes('json') ? 'json' : (r.mimeType||'').includes('html') ? 'html' : 'txt';
      const name = String(++n).padStart(3,'0') + '.' + ext;
      const text = body.base64Encoded ? Buffer.from(body.body, 'base64').toString('utf8') : body.body;
      fs.writeFileSync(path.join(outDir, name), text);
      rec.file = name; rec.bytes = text.length; rec.mimeType = r.mimeType;
      rec.preview = text.slice(0, 160);
    } catch (e) { rec.error = e.message; }
  }
  if (!isStatic) index.push(rec);
}
fs.writeFileSync(path.join(outDir, '_index.json'), JSON.stringify({ finalUrl: navs[navs.length-1], navigations: navs, capturedAt: new Date().toISOString(), requests: index }, null, 2));
console.log('finalUrl', navs[navs.length-1]);
console.log('navigations', navs);
console.log('captured', n, 'bodies;', index.length, 'non-static requests');
for (const r of index) console.log([r.status, r.bytes ?? r.size, r.mimeType, r.url, r.file||r.error||''].join(' | '));
await b.send('Target.detachFromTarget', { sessionId: p.sessionId }).catch(()=>{});
b.close();
setTimeout(()=>process.exit(0), 200);
