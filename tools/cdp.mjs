// Minimal Chrome DevTools Protocol client over WebSocket (no deps).
import fs from 'node:fs';
import os from 'node:os';

export function discoverWs() {
  const p = os.homedir() + '/Library/Application Support/Google/Chrome/DevToolsActivePort';
  const lines = fs.readFileSync(p, 'utf8').trim().split('\n');
  return { port: Number(lines[0]), wsPath: lines[1] };
}

export class CDP {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); this.handlers = new Map(); }

  static async connect(wsUrl) {
    const ws = new WebSocket(wsUrl);
    const c = new CDP(ws);
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = (e) => rej(new Error('ws error ' + (e.message||''))); });
    ws.onmessage = (e) => c._onMessage(e.data);
    return c;
  }

  static async attachBrowser() {
    const { port, wsPath } = discoverWs();
    return CDP.connect(`ws://127.0.0.1:${port}${wsPath}`);
  }

  static async attachTo(port) {
    const r = await fetch(`http://127.0.0.1:${port}/json/version`);
    const j = await r.json();
    return CDP.connect(j.webSocketDebuggerUrl);
  }

  _onMessage(raw) {
    const msg = JSON.parse(raw);
    if (msg.id !== undefined && this.pending.has(msg.id)) {
      const { resolve, reject } = this.pending.get(msg.id);
      this.pending.delete(msg.id);
      msg.error ? reject(new Error(msg.error.message + ' ' + JSON.stringify(msg.error.data||''))) : resolve(msg.result);
      return;
    }
    if (msg.method) {
      const hs = this.handlers.get(msg.method) || [];
      for (const h of hs) { try { h(msg.params, msg.sessionId); } catch (e) {} }
      const all = this.handlers.get('*') || [];
      for (const h of all) { try { h(msg); } catch (e) {} }
    }
  }

  on(method, fn) {
    if (!this.handlers.has(method)) this.handlers.set(method, []);
    this.handlers.get(method).push(fn);
    return () => { const a = this.handlers.get(method); const i = a.indexOf(fn); if (i >= 0) a.splice(i,1); };
  }

  send(method, params = {}, sessionId) {
    const id = ++this.id;
    const payload = { id, method, params };
    if (sessionId) payload.sessionId = sessionId;
    this.ws.send(JSON.stringify(payload));
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      setTimeout(() => { if (this.pending.has(id)) { this.pending.delete(id); reject(new Error('timeout: ' + method)); } }, 20000);
    });
  }

  close() { try { this.ws.close(); } catch {} }
}

export async function listPageTargets(browser) {
  const { targetInfos } = await browser.send('Target.getTargets');
  return targetInfos.filter(t => t.type === 'page');
}

export async function attachToPage(browser, targetId) {
  const { sessionId } = await browser.send('Target.attachToTarget', { targetId, flatten: true });
  const s = {
    sessionId,
    send: (m, p) => browser.send(m, p, sessionId),
    evaluate: async (expression, opts = {}) => {
      const r = await browser.send('Runtime.evaluate', {
        expression, awaitPromise: true, returnByValue: true, userGesture: true, ...opts,
      }, sessionId);
      if (r.exceptionDetails) throw new Error('EvalError: ' + (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
      return r.result.value;
    },
  };
  return s;
}
