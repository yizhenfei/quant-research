import { CDP } from './cdp.mjs';
import fs from 'node:fs';
const url = process.argv[2];
const b = await CDP.attachTo(9333);
const { targetId } = await b.send('Target.createTarget', { url: 'about:blank' });
const { sessionId } = await b.send('Target.attachToTarget', { targetId, flatten: true });
const send = (m, p) => b.send(m, p, sessionId);
const cookies = JSON.parse(fs.readFileSync('/tmp/jq_cookies.json','utf8'))
  .filter(c => /joinquant\.com$/.test(c.domain.replace(/^\./,'')) && c.domain.includes('www'));
await send('Network.enable'); await send('Page.enable');
await send('Network.setCookies', { cookies: cookies.map(({name,value,domain,httpOnly,secure})=>({name,value,domain,httpOnly,secure,path:'/'})) });
await send('Page.navigate', { url });
await new Promise(r=>setTimeout(r, 16000));
const r = await send('Runtime.evaluate', { expression: `JSON.stringify({bt: window.backtestId, algo: window.algorithmId, url: location.href, s: (document.body.innerText.match(/策略收益\\s*\\n?\\s*([-\\d.]+%)/)||[])[1], set: (document.body.innerText.match(/设置：[^\\n]*/)||[])[0]})`, returnByValue: true });
console.log(url.replace(/.*backtestId=/,''), '=>', r.result.value);
await b.send('Target.closeTarget', { targetId }).catch(()=>{});
b.close(); setTimeout(()=>process.exit(0), 150);
