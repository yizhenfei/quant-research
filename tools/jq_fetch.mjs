// Drive dedicated headless Chrome: set cookies, open a JoinQuant backtest, capture all XHR.
import { CDP } from './cdp.mjs';
import fs from 'node:fs';
import path from 'node:path';

const url = process.argv[2];
const outDir = process.argv[3];
const settleMs = Number(process.argv[4] || 12000);
const PORT = 9333, PROFILE = '/tmp/dsh-chrome-profile';
const log = (...a) => console.log(new Date().toISOString().slice(11,19), ...a);

fs.mkdirSync(outDir, { recursive: true });
const cookies = JSON.parse(fs.readFileSync('/tmp/jq_cookies.json','utf8'));

const b = await CDP.attachTo(PORT);
log('browser connected');
const { targetId } = await b.send('Target.createTarget', { url: 'about:blank' });
log('target', targetId);
const p = await (async () => {
  const { sessionId } = await b.send('Target.attachToTarget', { targetId, flatten: true });
  const send = (m, params) => b.send(m, params, sessionId);
  return {
    sessionId, send,
    evaluate: async (expression) => {
      const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
      if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
      return r.result.value;
    },
  };
})();

await p.send('Page.enable');
await p.send('Network.enable', { maxTotalBufferSize: 400*1024*1024, maxResourceBufferSize: 200*1024*1024 });
await p.send('Runtime.enable');
log('domains enabled');

const clean = cookies
  .filter(c => /joinquant\.com$/.test(c.domain.replace(/^\./,'')))
  .map(({name, value, domain, path:pth, secure, httpOnly, sameSite, expires}) => ({
    name, value, domain, path: pth || '/', secure, httpOnly,
    sameSite: (sameSite === 'None' || sameSite === 'Lax' || sameSite === 'Strict') ? sameSite : (sameSite === undefined ? undefined : sameSite),
    ...(expires > 0 ? { expires } : {}),
  }));
const setRes = await p.send('Network.setCookies', { cookies: clean });
log('cookies set', clean.length);
const after = await p.send('Network.getAllCookies');
log('cookies now', after.cookies.filter(c=>c.domain.includes('joinquant')).length);

await p.send('Emulation.setUserAgentOverride', {
  userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36',
  acceptLanguage: 'zh-CN,zh;q=0.9', platform: 'MacIntel',
});
await p.send('Emulation.setDeviceMetricsOverride', { width: 1600, height: 1200, deviceScaleFactor: 1, mobile: false });

const reqs = new Map();
b.on('Network.requestWillBeSent', (pr) => {
  reqs.set(pr.requestId, { url: pr.request.url, method: pr.request.method, type: pr.type });
});
b.on('Network.responseReceived', (pr) => {
  const r = reqs.get(pr.requestId) || {};
  reqs.set(pr.requestId, { ...r, status: pr.response.status, mimeType: pr.response.mimeType });
});
b.on('Network.loadingFinished', (pr) => { const r = reqs.get(pr.requestId); if (r) r.finished = true; });
b.on('Network.loadingFailed', (pr) => { const r = reqs.get(pr.requestId); if (r) { r.failed = true; r.finished = true; r.err = pr.errorText; } });
const navs = [];
b.on('Page.frameNavigated', (pr) => { if (!pr.frame.parentId) navs.push(pr.frame.url); });

log('navigate...');
await p.send('Page.navigate', { url });
for (let i = 0; i < 30; i++) {
  await new Promise(r => setTimeout(r, 1000));
  const inflight = [...reqs.values()].filter(r => r.url && !r.finished).length;
  if (i > 3 && inflight === 0) { log('network idle at', i, 's'); break; }
}
await new Promise(r => setTimeout(r, 3000));
let state = await p.evaluate('JSON.stringify({url: location.href, title: document.title, login: window.g_isLogin, bt: window.backtestId, body: document.body.innerText.slice(0,300)})');
log('state', state);

const items = [...reqs.entries()];
const index = [];
let n = 0;
for (const [requestId, r] of items) {
  if (!r.url || r.failed) continue;
  const staticRe = /\.(js|css|png|jpg|jpeg|gif|svg|woff2?|ttf|ico|webp)(\?|$)/i;
  if (staticRe.test(r.url)) continue;
  const rec = { url: r.url, method: r.method, status: r.status, mimeType: r.mimeType, file: null };
  if (r.status && r.status < 400) {
    try {
      const body = await p.send('Network.getResponseBody', { requestId });
      const text = body.base64Encoded ? Buffer.from(body.body, 'base64').toString('utf8') : body.body;
      const ext = (r.mimeType||'').includes('json') ? 'json' : (r.mimeType||'').includes('html') ? 'html' : 'txt';
      rec.file = String(++n).padStart(3,'0') + '.' + ext;
      fs.writeFileSync(path.join(outDir, rec.file), text);
      rec.bytes = text.length;
    } catch (e) { rec.error = e.message; }
  }
  index.push(rec);
}
fs.writeFileSync(path.join(outDir, '_index.json'), JSON.stringify({ requestedUrl: url, finalUrl: navs[navs.length-1], navigations: navs, state, capturedAt: new Date().toISOString(), requests: index }, null, 2));
log('DONE bodies=' + n);
for (const r of index) console.log([r.status, r.bytes ?? '-', (r.mimeType||'').slice(0,24), r.url.slice(0,150), r.file || r.error || ''].join(' | '));
b.close(); setTimeout(()=>process.exit(0), 200);
