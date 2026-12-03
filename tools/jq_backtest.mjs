#!/usr/bin/env /Users/zuoyiwei/.local/node/bin/node
/**
 * Fast direct Playwright CLI for JoinQuant backtests & parameter sweeps.
 * Reuses the same headless Chrome + storage-state.json as playwright-headless MCP,
 * without Codex / MCP round-trip overhead.
 *
 * Usage:
 *   jq_backtest.mjs run --url <editorUrl> [--code <file>] [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--capital N] [--frequency day|minute] [--no-points] [--no-wait] [--export <dir>] [--no-lint] [--timeout 600] [--json <out>]
 *   jq_backtest.mjs sync --url <editorUrl> --code <file> [--start ...] [--end ...] [--capital ...] [--frequency day|minute] [--no-lint]
 *   jq_backtest.mjs create --name <strategyName> [--code <file>] [--no-lint]
 *   jq_backtest.mjs export --id <backtestId> --out <dir>
 *   jq_backtest.mjs sweep --url <editorUrl> --param <NAME> --values <v1,v2,...> [--code <file>] [--start ...] [--end ...] [--capital ...] [--frequency day|minute] [--no-points] [--no-wait] [--json <out>]
 *   jq_backtest.mjs metrics --ids <id1,id2,...> [--wait] [--timeout 600] [--json <out>]
 *   jq_backtest.mjs list [--strategies] [--limit 15]
 */
import { createRequire } from 'module';
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';
import { execFileSync } from 'child_process';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const require = createRequire(import.meta.url);
const { chromium } = require('/Users/zuoyiwei/.local/node/lib/node_modules/@playwright/mcp/node_modules/playwright');

const STORAGE_STATE = '/Users/zuoyiwei/.antigravity-chrome-profile/storage-state.json';
const CHROME_PATH = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const BASE_URL = 'https://www.joinquant.com';
const UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';

function parseArgs(argv) {
  const cmd = argv[0];
  const opts = { _: [] };
  for (let i = 1; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith('--')) {
      const key = a.slice(2);
      const next = argv[i + 1];
      if (!next || next.startsWith('--')) {
        opts[key] = true;
      } else {
        opts[key] = next;
        i++;
      }
    } else {
      opts._.push(a);
    }
  }
  return { cmd, opts };
}

function makeTimer() {
  const t0 = Date.now();
  let last = t0;
  return (label, extra = '') => {
    const now = Date.now();
    const elapsed = ((now - t0) / 1000).toFixed(2);
    const delta = ((now - last) / 1000).toFixed(2);
    last = now;
    console.error(`[+${elapsed}s | Δ${delta}s] ${label}${extra ? ' — ' + extra : ''}`);
    return Number(elapsed);
  };
}

function resolveEditorUrl(opts) {
  if (opts.url) return opts.url;
  if (opts['algorithm-id']) {
    return `https://www.joinquant.com/algorithm/index/edit?algorithmId=${opts['algorithm-id']}`;
  }
  throw new Error('Missing --url or --algorithm-id');
}

async function launchSession() {
  if (!fs.existsSync(STORAGE_STATE)) {
    console.error('LOGIN_REQUIRED: storage-state.json not found at ' + STORAGE_STATE);
    process.exit(2);
  }
  const browser = await chromium.launch({
    headless: true,
    executablePath: CHROME_PATH,
    args: ['--no-first-run', '--no-default-browser-check'],
  });
  const context = await browser.newContext({
    storageState: STORAGE_STATE,
    viewport: { width: 1440, height: 900 },
  });
  return { browser, context };
}

async function checkAuthOrCaptcha(page) {
  const url = page.url();
  if (url.includes('/user/login')) {
    console.error('LOGIN_REQUIRED');
    process.exit(2);
  }
  const hasCaptcha = await page.evaluate(() => {
    const txt = document.body?.innerText || '';
    return /滑动验证|安全验证|人机验证|geetest|captcha/i.test(txt) && !!document.querySelector('.geetest_widget, iframe[src*="captcha"]');
  }).catch(() => false);
  if (hasCaptcha) {
    console.error('CAPTCHA_REQUIRED');
    process.exit(3);
  }
}

async function dismissModals(page) {
  return page.evaluate(() => {
    for (const dialog of document.querySelectorAll('.bootstrap-dialog')) {
      if (dialog.innerText.includes('为了合理优化资源')) {
        [...dialog.querySelectorAll('button')].find(btn => btn.textContent.trim() === '确定')?.click();
      }
    }
    for (const tip of document.querySelectorAll('.pythonTipDialog')) {
      tip.querySelector('.close')?.click();
      tip.style.display = 'none';
    }
  });
}

async function openEditor(page, editorUrl, mark) {
  await page.goto(editorUrl, { waitUntil: 'domcontentloaded', timeout: 30000 });
  await checkAuthOrCaptcha(page);
  await page.waitForFunction(() => !!(document.querySelector('.ace_editor') && window.ace), { timeout: 20000 });
  await dismissModals(page);
  mark('Editor loaded', page.url());
}

async function updateSettings(page, { start, end, capital, frequency }, mark) {
  if (frequency) {
    if (!['day', 'minute'].includes(frequency)) throw new Error('Expected --frequency day or minute');
    await page.locator('#frequency').evaluate((input, value) => {
      input.value = value;
      input.dispatchEvent(new Event('change', { bubbles: true }));
    }, frequency);
  }

  if (!start && !end && !capital) return;
  const res = await page.evaluate(({ start, end, capital }) => {
    const setVal = (el, val) => {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      setter.call(el, val);
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
      el.dispatchEvent(new Event('blur', { bubbles: true }));
    };
    const inputs = [...document.querySelectorAll('input')].filter(i => i.offsetParent !== null);
    const dateInputs = inputs.filter(i => /^\d{4}-\d{2}-\d{2}/.test(i.value.trim()));
    const capInput = inputs.find(i => /^\d+(\.\d+)?$/.test(i.value.trim()) && Number(i.value.trim()) >= 1000);
    const updated = {};
    if (start && dateInputs[0]) {
      const s = start.length === 10 ? `${start} 00:00:00` : start;
      setVal(dateInputs[0], s);
      updated.start = dateInputs[0].value;
    }
    if (end && dateInputs[1]) {
      const e = end.length === 10 ? `${end} 23:59:59` : end;
      setVal(dateInputs[1], e);
      updated.end = dateInputs[1].value;
    }
    if (capital && capInput) {
      setVal(capInput, String(capital));
      updated.capital = capInput.value;
    }
    return updated;
  }, { start, end, capital });
  await page.waitForTimeout(250);
  mark('Updated settings', JSON.stringify(res));
}

async function setCodeAndSave(page, code, mark) {
  const info = await page.evaluate((src) => {
    const ed = window.ace.edit(document.querySelector('.ace_editor'));
    const oldLen = ed.getValue().length;
    ed.setValue(src, -1);
    return { oldLen, newLen: ed.getValue().length };
  }, code);
  const saveResp = page.waitForResponse(
    r => r.url().includes('save') || r.url().includes('/algorithm/'),
    { timeout: 10000 }
  ).catch(() => null);
  await page.evaluate(() => {
    const el = [...document.querySelectorAll('[title*="保存"], .save, button, span, div')]
      .find(e => e.getAttribute('title')?.includes('保存') || e.textContent.replace(/\s+/g, '') === '保存');
    if (el) el.click();
  });
  await saveResp;
  await page.waitForTimeout(350);
  mark('Injected code & saved', `${info.oldLen} -> ${info.newLen} chars`);
}

async function submitRunBacktest(context, page, mark, noPoints) {
  let resolveBid;
  const bidPromise = new Promise(r => { resolveBid = r; });

  const onResponse = async (resp) => {
    const url = resp.url();
    if (!url.includes('backtest') && !url.includes('buildBacktest')) return;
    try {
      const ct = resp.headers()['content-type'] || '';
      if (!ct.includes('json')) return;
      const j = await resp.json();
      const bid = j?.data?.backtestId || j?.backtestId || j?.data?.id;
      if (bid && typeof bid === 'string' && bid.length >= 16) {
        resolveBid({ backtestId: bid, source: 'xhr', page });
      }
    } catch {}
  };
  const onFrameNav = (frame) => {
    if (frame !== page.mainFrame()) return;
    const m = frame.url().match(/backtestId=([a-f0-9]+)/i);
    if (m) resolveBid({ backtestId: m[1], source: 'same-tab-nav', page });
  };
  const onNewPage = async (np) => {
    await np.waitForLoadState('domcontentloaded', { timeout: 15000 }).catch(() => {});
    const m = np.url().match(/backtestId=([a-f0-9]+)/i);
    if (m) resolveBid({ backtestId: m[1], source: 'new-tab', page: np });
  };

  page.on('response', onResponse);
  page.on('framenavigated', onFrameNav);
  context.on('page', onNewPage);

  try {
    if (noPoints) {
      await page.evaluate(() => {
        localStorage.removeItem('backtestBuckleIntegral');
        document.querySelectorAll('input[name=useCredit]').forEach(el => el.remove());
      });
    }
    const runBtn = page.getByText('运行回测', { exact: true }).first();
    if (await runBtn.isVisible({ timeout: 2500 }).catch(() => false)) {
      await runBtn.click();
    } else {
      const ok = await page.evaluate(() => {
        const c = [...document.querySelectorAll('button, a, span, div')]
          .filter(e => e.textContent.replace(/\s+/g, '') === '运行回测');
        if (!c.length) return false;
        c[c.length - 1].click();
        return true;
      });
      if (!ok) throw new Error('Could not find "运行回测" button');
    }

    let active = true;
    const inspectPointsDialog = block => {
      for (const box of document.querySelectorAll('.deduct-credit-modal,.modal,[role=dialog]')) {
        if (!box.getClientRects().length || !/免费回测时[长间]不足|消耗.{0,8}积分|是否继续运行/.test(box.innerText)) continue;
        if (block) return 'blocked';
        const buttons = [...box.querySelectorAll('button,a,[role=button],input[type=button]')];
        const label = btn => (btn.value || btn.textContent).trim();
        const confirm = buttons.find(btn => label(btn) === '继续运行') ||
          buttons.find(btn => /^(确定|确认|继续|确认运行)$/.test(label(btn))) ||
          buttons.find(btn => btn.matches('.btn-primary') && !/充值|延长|购买|会员|取消/.test(label(btn)));
        if (!confirm) continue;
        const checkbox = box.querySelector('input[type=checkbox]');
        if (box.innerText.includes('今日不再提示')) {
          if (checkbox && !checkbox.checked) checkbox.click();
          else if (!checkbox) {
            const toggle = buttons.find(btn => label(btn) === '今日不再提示');
            if (toggle && !toggle.querySelector('.icon-check')) toggle.click();
          }
        }
        confirm.click();
        return 'confirmed';
      }
    };
    const modal = (async () => {
      while (active) {
        const state = await page.evaluate(inspectPointsDialog, Boolean(noPoints)).catch(() => null);
        if (state === 'blocked') {
          throw new Error('POINTS_REQUIRED');
        }
        if (state === 'confirmed') {
          console.error('[INFO] Confirmed JoinQuant points usage modal');
          break;
        }
        await new Promise(resolve => setTimeout(resolve, 75));
      }
      return bidPromise;
    })();
    let timer;
    const timeout = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error('TIMEOUT_WAITING_BACKTEST_ID')), 20000);
    });
    const result = await Promise.race([bidPromise, modal, timeout]).finally(() => {
      active = false;
      clearTimeout(timer);
    });
    mark('Submitted "运行回测"', `backtestId=${result.backtestId} via ${result.source}`);
    return result;
  } finally {
    page.off('response', onResponse);
    page.off('framenavigated', onFrameNav);
    context.off('page', onNewPage);
  }
}

const metricFields = [
  ['策略收益', 'algorithm_return', 'totalReturn', true],
  ['策略年化收益', 'annual_algo_return', 'annualizedReturn', true],
  ['超额收益', 'excess_return', 'excessReturn', true],
  ['基准收益', 'benchmark_return', 'benchmarkReturn', true],
  ['阿尔法', 'alpha', 'alpha'], ['贝塔', 'beta', 'beta'], ['夏普比率', 'sharpe', 'sharpeRatio'],
  ['最大回撤', 'max_drawdown', 'maxDrawdown', true], ['胜率', 'win_ratio', 'winRate', true],
  ['盈亏比', 'profit_loss_ratio', 'profitLossRatio'],
];

function extractMetrics(data) {
  const metrics = {};
  for (const [label, key, alias, percent] of metricFields) {
    const value = data[key] ?? data[alias];
    if (!['number', 'string'].includes(typeof value)) continue;
    const raw = String(value).trim();
    const num = Number(raw.replace(/%$/, ''));
    if (!raw || !Number.isFinite(num)) continue;
    metrics[label] = percent ? (raw.endsWith('%') ? raw : (100 * num).toFixed(2) + '%') : num.toFixed(3);
  }
  return metrics;
}

async function readMetrics(backtestId, { wait, timeoutSec }, mark) {
  const url = BASE_URL + '/algorithm/backtest/detail?backtestId=' + backtestId;
  const cookies = loadCookieHeader();
  const deadline = Date.now() + timeoutSec * 1000;
  let metrics = {};
  do {
    try {
      const [result, stats] = await Promise.all([
        jqApiGet(cookies, backtestId, '/algorithm/backtest/result', { backtestId, offset: 0, userRecordOffset: 0 }),
        jqApiGet(cookies, backtestId, '/algorithm/backtest/stats', { backtestId }),
      ]);
      const state = result?.data?.result || {};
      const status = String(state.status ?? result?.data?.state ?? '');
      metrics = { ...extractMetrics(state), ...extractMetrics(state.metrics || {}), ...extractMetrics(stats?.data || {}) };
      if (/^(failed|failure|error|cancelled|aborted|回测失败)$/i.test(status)) {
        return { backtestId, url, status: 'failed', metrics };
      }
      const complete = /^(2|done|success|completed|finished|完成)$/i.test(status);
      const coreMetrics = (metrics['策略收益'] || metrics['策略年化收益']) && metrics['最大回撤'];
      if (coreMetrics || (complete && Object.keys(metrics).length && !wait)) {
        mark('Metrics ready', backtestId);
        return { backtestId, url, status: 'done', metrics };
      }
      if (!wait) return { backtestId, url, status: complete ? 'finalizing' : 'running', metrics };
    } catch (err) {
      if (!wait) throw err;
      mark('Retrying metrics request', err.message);
    }
    await new Promise(resolve => setTimeout(resolve, 3000));
  } while (Date.now() < deadline);
  return { backtestId, url, status: 'timeout', metrics };
}

function formatMarkdownTable(rows, keyCol = 'Run') {
  const cols = ['策略收益', '策略年化收益', '超额收益', '基准收益', '阿尔法', '贝塔', '夏普比率', '最大回撤', '胜率', '盈亏比'];
  const header = `| ${keyCol} | backtestId | ${cols.join(' | ')} |`;
  const sep = `|---|---|${cols.map(() => '---:').join('|')}|`;
  const lines = rows.map(r => {
    const idShort = `[${r.backtestId.slice(0, 8)}](${r.url})`;
    const vals = cols.map(c => r.metrics?.[c] ?? '--');
    return `| ${r.label} | ${idShort} | ${vals.join(' | ')} |`;
  });
  return [header, sep, ...lines].join('\n');
}

function replaceParam(code, paramName, value) {
  const re = new RegExp(`^([ \\t]*${paramName}[ \\t]*=[ \\t]*)([^#\\r\\n]+)(.*)$`, 'm');
  if (!re.test(code)) {
    throw new Error(`Parameter "${paramName}" assignment not found in strategy code`);
  }
  return code.replace(re, `$1${value}$3`);
}

function runPreflightLint(codePath, opts, mark) {
  if (!codePath || opts['no-lint']) return;
  const lintScript = path.join(__dirname, 'jq_lint.py');
  if (!fs.existsSync(lintScript)) return;
  try {
    const out = execFileSync('python3', [lintScript, codePath], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
    if (out.trim()) console.error(out.trim());
    mark('Preflight lint passed', path.basename(codePath));
  } catch (err) {
    if (err.stdout) console.error(err.stdout.toString().trim());
    if (err.stderr) console.error(err.stderr.toString().trim());
    throw new Error(`Preflight lint failed for ${codePath} (pass --no-lint to bypass)`);
  }
}

function loadCookieHeader() {
  if (!fs.existsSync(STORAGE_STATE)) {
    console.error('LOGIN_REQUIRED: storage-state.json not found at ' + STORAGE_STATE);
    process.exit(2);
  }
  const st = JSON.parse(fs.readFileSync(STORAGE_STATE, 'utf8'));
  const cookies = (st.cookies || []).filter(c => /joinquant\.com$/i.test(String(c.domain || '').replace(/^\./, '')));
  if (!cookies.length) {
    console.error('LOGIN_REQUIRED: no joinquant.com cookies in storage-state.json');
    process.exit(2);
  }
  return cookies.map(c => `${c.name}=${c.value}`).join('; ');
}

async function jqApiGet(cookieHeader, backtestId, apiPath, params = {}) {
  const qs = new URLSearchParams(params).toString();
  const url = `${BASE_URL}${apiPath}${qs ? '?' + qs : ''}`;
  const resp = await fetch(url, {
    headers: {
      Cookie: cookieHeader,
      'User-Agent': UA,
      Referer: `${BASE_URL}/algorithm/backtest/detail?backtestId=${backtestId}`,
      'X-Requested-With': 'XMLHttpRequest',
    },
    redirect: 'follow',
  });
  if (resp.url.includes('/user/login')) {
    console.error('LOGIN_REQUIRED');
    process.exit(2);
  }
  const text = await resp.text();
  if (/^\s*</.test(text) && /geetest_widget|滑动验证|人机验证/i.test(text)) {
    console.error('CAPTCHA_REQUIRED');
    process.exit(3);
  }
  if (/^\s*<!doctype|^\s*<html/i.test(text)) {
    console.error('LOGIN_REQUIRED: received HTML instead of JSON from ' + apiPath);
    process.exit(2);
  }
  const payload = JSON.parse(text);
  const markers = [payload?.msg, payload?.message, payload?.code, payload?.status];
  if (markers.includes('CAPTCHA_REQUIRED')) {
    console.error('CAPTCHA_REQUIRED');
    process.exit(3);
  }
  if (markers.includes('LOGIN_REQUIRED')) {
    console.error('LOGIN_REQUIRED');
    process.exit(2);
  }
  return payload;
}

function csvCell(v) {
  if (v === null || v === undefined) return '';
  const s = String(v);
  if (/[",\r\n]/.test(s)) return `"${s.replace(/"/g, '""')}"`;
  return s;
}

function writeCsv(filePath, headers, rows) {
  const lines = [headers.join(',')];
  for (const r of rows) {
    lines.push(headers.map(h => csvCell(r[h])).join(','));
  }
  fs.writeFileSync(filePath, lines.join('\n') + '\n', 'utf8');
}

async function exportBacktestData(backtestId, outDir, mark) {
  fs.mkdirSync(outDir, { recursive: true });
  const cookieHeader = loadCookieHeader();

  // 1. Metadata & summary metrics
  const [statsRes, rtRes, riskRes, errRes] = await Promise.all([
    jqApiGet(cookieHeader, backtestId, '/algorithm/backtest/stats', { backtestId }),
    jqApiGet(cookieHeader, backtestId, '/algorithm/backtest/runTimeInfo', { backtestId, ajax: '1' }),
    jqApiGet(cookieHeader, backtestId, '/algorithm/backtest/risk', { backtestId }).catch(() => ({})),
    jqApiGet(cookieHeader, backtestId, '/algorithm/backtest/error', { backtestId }),
  ]);
  const rt = rtRes?.data || {};
  const stats = statsRes?.data || {};
  const risk = riskRes?.data?.risk || {};
  mark('Fetched stats & metadata', `status=${rt.status ?? '?'}`);

  // 2. Paged daily returns (/algorithm/backtest/result)
  const msToBjDate = (ms) => {
    const d = new Date(Number(ms) + 8 * 3600 * 1000);
    return d.toISOString().slice(0, 10);
  };
  const msToBjDateTime = (ms) => {
    const d = new Date(Number(ms) + 8 * 3600 * 1000);
    return d.toISOString().slice(0, 19).replace('T', ' ');
  };

  let offset = 0;
  let urec = 0;
  const series = {};
  const addSeries = (name, obj) => {
    const times = obj?.time || [];
    const vals = obj?.value || [];
    if (!series[name]) series[name] = new Map();
    for (let i = 0; i < times.length; i++) {
      series[name].set(Number(times[i]), vals[i]);
    }
  };
  const extraRecordKeys = new Set();

  while (true) {
    const r = await jqApiGet(cookieHeader, backtestId, '/algorithm/backtest/result', {
      backtestId,
      offset: String(offset),
      userRecordOffset: String(urec),
    });
    const data = r?.data || {};
    const res = data.result || {};
    const ov = res.overallReturn || {};
    const times = ov.time || [];
    if (!times.length) break;

    addSeries('strategy_ret', ov);
    addSeries('benchmark_ret', res.benchmark);
    addSeries('daily_profit', res.gains?.earn);
    addSeries('daily_loss', res.gains?.lose);
    addSeries('daily_buy_value', res.orders?.buy);
    addSeries('daily_sell_value', res.orders?.sell);
    const userRec = data.userRecord || res.userRecord || {};
    for (const k of Object.keys(userRec)) {
      if (userRec[k]?.time) {
        extraRecordKeys.add(k);
        addSeries(`ur:${k}`, userRec[k]);
      }
    }
    offset += times.length;
    urec += times.length;
  }

  const allTs = Array.from((series.strategy_ret || new Map()).keys()).sort((a, b) => a - b);
  // JoinQuant overallReturn.value is in percentage (e.g., 109.84 -> +109.84%) or decimal?
  // Compare last value with stats.algorithm_return (decimal, e.g., 1.0984) to detect scale automatically.
  const lastRawRet = allTs.length ? Number(series.strategy_ret.get(allTs[allTs.length - 1])) : 0;
  const statsAlgoRet = Number(stats.algorithm_return);
  const isAlreadyPct = Number.isFinite(statsAlgoRet) && Math.abs(statsAlgoRet) > 1e-6
    ? Math.abs(lastRawRet / statsAlgoRet) > 10
    : Math.abs(lastRawRet) > 5;
  const toPct = (v) => (v === undefined || v === null ? '' : Number((isAlreadyPct ? Number(v) : Number(v) * 100).toFixed(4)));
  const toDec = (v) => (v === undefined || v === null ? null : (isAlreadyPct ? Number(v) / 100 : Number(v)));

  const dailyRows = allTs.map(ts => {
    const sRaw = series.strategy_ret?.get(ts);
    const bRaw = series.benchmark_ret?.get(ts);
    const sDec = toDec(sRaw);
    const bDec = toDec(bRaw);
    const exPct = sDec !== null && bDec !== null ? Number((((1 + sDec) / (1 + bDec) - 1) * 100).toFixed(4)) : '';
    const row = {
      date: msToBjDate(ts),
      datetime: msToBjDateTime(ts),
      strategy_cumulative_return_pct: toPct(sRaw),
      nav: sDec !== null ? Number((1 + sDec).toFixed(8)) : '',
      benchmark_cumulative_return_pct: toPct(bRaw),
      excess_return_pct: exPct,
      daily_profit: series.daily_profit?.get(ts) ?? '',
      daily_loss: series.daily_loss?.get(ts) ?? '',
      daily_buy_value: series.daily_buy_value?.get(ts) ?? '',
      daily_sell_value: series.daily_sell_value?.get(ts) ?? '',
    };
    for (const k of extraRecordKeys) {
      row[k] = series[`ur:${k}`]?.get(ts) ?? '';
    }
    return row;
  });

  const returnHeaders = [
    'date', 'datetime', 'strategy_cumulative_return_pct', 'nav',
    'benchmark_cumulative_return_pct', 'excess_return_pct',
    ...Array.from(extraRecordKeys),
    'daily_profit', 'daily_loss', 'daily_buy_value', 'daily_sell_value',
  ];
  writeCsv(path.join(outDir, 'daily_returns.csv'), returnHeaders, dailyRows);
  mark('Exported daily_returns.csv', `${dailyRows.length} days`);

  // 3. Paged daily positions & transactions
  async function pageByDate(apiPath, key) {
    const rows = [];
    const seen = new Set();
    let dateOff = '';
    for (let p = 0; p < 300; p++) {
      const r = await jqApiGet(cookieHeader, backtestId, apiPath, {
        backtestId,
        offset: '0',
        dateOffset: dateOff,
      });
      const batch = r?.data?.[key] || [];
      if (!batch.length) break;
      let added = 0;
      let maxDate = dateOff;
      for (const item of batch) {
        const h = JSON.stringify(item);
        if (!seen.has(h)) {
          seen.add(h);
          rows.push(item);
          added++;
        }
        const d = String(item.date || item.tradeDate || item.time || '').slice(0, 10);
        if (d && d > maxDate) maxDate = d;
      }
      if (!maxDate || maxDate === dateOff || added === 0) break;
      dateOff = maxDate;
    }
    return rows;
  }

  const [posRaw, txRaw] = await Promise.all([
    pageByDate('/algorithm/backtest/positionInfo', 'position'),
    pageByDate('/algorithm/backtest/transactionInfo', 'transaction'),
  ]);

  const posHeaders = [
    'date', 'security_code', 'security_name', 'side',
    'shares', 'close_or_settlement_price', 'market_value',
    'unrealized_pnl', 'average_open_cost', 'futures_holding_cost', 'margin',
    'daily_pnl', 'unrealized_pnl_pct', 'portfolio_weight_pct', 'total_value',
  ];
  const posRows = posRaw.map(p => ({
    date: p.date ?? '',
    security_code: p.security ?? p.code ?? '',
    security_name: p.stock ?? p.name ?? '',
    side: p.side ?? 'long',
    shares: p.trueAmount ?? p.amount ?? '',
    close_or_settlement_price: p.truePrice ?? p.price ?? '',
    market_value: p.value ?? '',
    unrealized_pnl: p.gain ?? p.profit ?? '',
    average_open_cost: p.trueAvgCost ?? p.avgCost ?? '',
    futures_holding_cost: p.holdCost ?? '',
    margin: p.margin ?? '',
    daily_pnl: p.dailyGains ?? '',
    unrealized_pnl_pct: p.trueGainPercent ?? p.gainPercent ?? '',
    portfolio_weight_pct: p.positionPersent ?? p.weight ?? '',
    total_value: p.totalValue ?? '',
  }));
  writeCsv(path.join(outDir, 'daily_positions.csv'), posHeaders, posRows);

  const txHeaders = [
    'datetime', 'security_code', 'security_name', 'side', 'shares', 'price',
    'value', 'commission', 'realized_pnl', 'order_type',
    'order_shares', 'limit_price', 'status',
  ];
  const txRows = txRaw.map(t => ({
    datetime: t.matchTime ?? `${t.date ?? ''} ${t.time ?? ''}`.trim(),
    security_code: t.security ?? t.code ?? '',
    security_name: t.stock ?? t.name ?? '',
    side: t.transaction ?? t.action ?? t.side ?? '',
    shares: t.trueAmount ?? t.amount ?? '',
    price: t.truePrice ?? t.price ?? '',
    value: t.total ?? t.value ?? '',
    commission: t.commission ?? '',
    realized_pnl: t.gains ?? '',
    order_type: t.type ?? '',
    order_shares: t.orderAmount ?? '',
    limit_price: t.limitPrice ?? '',
    status: t.status ?? '',
  }));
  writeCsv(path.join(outDir, 'transactions.csv'), txHeaders, txRows);
  mark('Exported positions & transactions', `positions=${posRows.length}, transactions=${txRows.length}`);

  // 4. Paged logs + errors
  const logLines = [];
  let loff = 0;
  for (let p = 0; p < 500; p++) {
    const lg = await jqApiGet(cookieHeader, backtestId, '/algorithm/backtest/log', {
      backtestId,
      offset: String(loff),
    });
    const d = lg?.data || {};
    const arr = d.logArr || [];
    for (const item of arr) {
      logLines.push(typeof item === 'string' ? item : JSON.stringify(item));
    }
    if (!arr.length || d.max) break;
    loff += arr.length;
  }
  const errArr = errRes?.data?.logArr || [];
  const logParts = ['=== 日志输出 ===', ...logLines];
  if (errArr.length) {
    logParts.push('', '=== 错误输出 ===', ...errArr.map(x => (typeof x === 'string' ? x : JSON.stringify(x))));
  }
  const fullLogText = logParts.join('\n') + '\n';
  fs.writeFileSync(path.join(outDir, 'backtest_logs.txt'), fullLogText, 'utf8');

  const errorCount = logLines.filter(l => /\bERROR\b/.test(l)).length + errArr.length;
  const warnCount = logLines.filter(l => /\bWARN(?:ING)?\b/.test(l)).length;
  mark('Exported backtest_logs.txt', `${logLines.length} lines (ERROR=${errorCount}, WARN=${warnCount})`);

  // 5. Write summary_metrics.json
  const summary = {
    strategy: rt.name || stats.name || '',
    backtest_id: backtestId,
    source_url: `${BASE_URL}/algorithm/backtest/detail?backtestId=${backtestId}`,
    configured_start_date: rt.startTime || '',
    configured_end_date: rt.endTime || '',
    first_trading_date: dailyRows[0]?.date || '',
    last_trading_date: dailyRows[dailyRows.length - 1]?.date || '',
    initial_capital_cny: rt.money ?? stats.money ?? null,
    log_audit: {
      total_lines: logLines.length,
      error_count: errorCount,
      warn_count: warnCount,
    },
    metrics: {
      trading_days: dailyRows.length,
      ...stats,
    },
    monthly_risk: risk,
  };
  fs.writeFileSync(path.join(outDir, 'summary_metrics.json'), JSON.stringify(summary, null, 2) + '\n', 'utf8');

  return {
    backtestId,
    outDir: path.resolve(outDir),
    tradingDays: dailyRows.length,
    positions: posRows.length,
    transactions: txRows.length,
    logLines: logLines.length,
    errorCount,
    warnCount,
  };
}

async function cmdRun(opts) {
  const mark = makeTimer();
  const editorUrl = resolveEditorUrl(opts);
  if (opts.code) runPreflightLint(opts.code, opts, mark);
  const code = opts.code ? fs.readFileSync(opts.code, 'utf8') : null;
  const { browser, context } = await launchSession();
  mark('Launched headless Chrome');
  let backtestId = null;
  let result = null;
  try {
    const page = await context.newPage();
    await openEditor(page, editorUrl, mark);
    await updateSettings(page, { start: opts.start, end: opts.end, capital: opts.capital, frequency: opts.frequency }, mark);
    if (code !== null) await setCodeAndSave(page, code, mark);

    const sub = await submitRunBacktest(context, page, mark, opts['no-points']);
    backtestId = sub.backtestId;
    const wait = !opts['no-wait'];
    const timeoutSec = Number(opts.timeout || 600);
    result = {
      label: 'run',
      backtestId: sub.backtestId,
      url: `${BASE_URL}/algorithm/backtest/detail?backtestId=${sub.backtestId}`,
      status: 'submitted',
      metrics: {},
    };
    if (wait) {
      const m = await readMetrics(sub.backtestId, { wait: true, timeoutSec }, mark);
      result = { label: 'run', ...m };
    }
  } finally {
    await browser.close();
  }

  let exported = null;
  if (opts.export && backtestId && result.status === 'done') {
    exported = await exportBacktestData(backtestId, opts.export, mark);
  }
  const totalSec = mark('Total wall-clock time');
  const out = { totalSec, ...result, ...(exported ? { exported } : {}) };
  if (opts.json) fs.writeFileSync(opts.json, JSON.stringify(out, null, 2));
  console.log(!opts['no-wait'] ? formatMarkdownTable([result]) : JSON.stringify(out, null, 2));
}

async function cmdSync(opts) {
  const mark = makeTimer();
  const editorUrl = resolveEditorUrl(opts);
  if (!opts.code) throw new Error('sync requires --code <file>');
  runPreflightLint(opts.code, opts, mark);
  const code = fs.readFileSync(opts.code, 'utf8');
  const { browser, context } = await launchSession();
  mark('Launched headless Chrome');
  try {
    const page = await context.newPage();
    await openEditor(page, editorUrl, mark);
    await updateSettings(page, { start: opts.start, end: opts.end, capital: opts.capital, frequency: opts.frequency }, mark);
    await setCodeAndSave(page, code, mark);

    // Reload and verify exact match
    await page.reload({ waitUntil: 'domcontentloaded', timeout: 30000 });
    await checkAuthOrCaptcha(page);
    await page.waitForFunction(() => !!(document.querySelector('.ace_editor') && window.ace), { timeout: 20000 });
    const verified = await page.evaluate(() => window.ace.edit(document.querySelector('.ace_editor')).getValue());
    const exactMatch = verified === code;
    mark('Reload-verified sync', `exactMatch=${exactMatch} (${verified.length}/${code.length} chars)`);
    const totalSec = mark('Total wall-clock time');
    const out = { editorUrl, codeFile: path.resolve(opts.code), chars: code.length, exactMatch, totalSec };
    console.log(JSON.stringify(out, null, 2));
    if (!exactMatch) process.exit(1);
  } finally {
    await browser.close();
  }
}

async function cmdCreate(opts) {
  const mark = makeTimer();
  if (!opts.name) throw new Error('create requires --name <strategyName>');
  if (opts.code) runPreflightLint(opts.code, opts, mark);
  const code = opts.code ? fs.readFileSync(opts.code, 'utf8') : null;
  const { browser, context } = await launchSession();
  mark('Launched headless Chrome');
  try {
    const page = await context.newPage();
    await page.goto(`${BASE_URL}/algorithm/index/list`, { waitUntil: 'domcontentloaded', timeout: 30000 });
    await checkAuthOrCaptcha(page);
    await page.waitForTimeout(1500);
    await dismissModals(page);

    const newPagePromise = context.waitForEvent('page', { timeout: 15000 }).catch(() => null);
    const navPromise = page.waitForURL(/algorithmId=/, { timeout: 15000 }).catch(() => null);

    // Click "新建策略"
    const clicked = await page.evaluate(() => {
      const btn = [...document.querySelectorAll('button, a, span, div')]
        .find(e => e.offsetParent !== null && /^新建策略$/.test(e.textContent.trim()));
      if (!btn) return false;
      btn.click();
      return true;
    });
    if (!clicked) throw new Error('Could not find "新建策略" button on /algorithm/index/list');

    // Handle optional dropdown menu (e.g., "股票策略" / "期货策略")
    await page.waitForTimeout(500);
    await page.evaluate((kind) => {
      const target = kind === 'futures' ? /期货/ : /股票|空白/;
      const item = [...document.querySelectorAll('a[href*="/algorithm/index/new?"]')]
        .find(e => e.offsetParent !== null && target.test(e.textContent.trim()) && e.textContent.trim().length <= 10);
      if (item) item.click();
    }, opts.type || 'stock');

    const [newTab] = await Promise.all([newPagePromise, navPromise]);
    const editorPage = newTab || page;
    await editorPage.waitForURL(/algorithmId=/, { timeout: 20000 });
    await editorPage.waitForFunction(() => !!(document.querySelector('.ace_editor') && window.ace), { timeout: 20000 });
    await dismissModals(editorPage);

    const m = editorPage.url().match(/algorithmId=([a-f0-9]+)/i);
    if (!m) throw new Error('Failed to parse algorithmId from URL: ' + editorPage.url());
    const algorithmId = m[1];
    mark('Created strategy', `algorithmId=${algorithmId}`);

    await editorPage.locator('.algo-title').evaluate(el => el.click());
    await editorPage.locator('#title-box').fill(opts.name);
    await editorPage.locator('#title-box').press('Tab');
    await editorPage.waitForFunction(name => document.querySelector('.algo-title')?.textContent.trim() === name, opts.name);
    const renamed = true;
    mark('Renamed strategy', opts.name);

    if (code !== null) {
      await setCodeAndSave(editorPage, code, mark);
    }

    const totalSec = mark('Total wall-clock time');
    const out = {
      algorithmId,
      editorUrl: `${BASE_URL}/algorithm/index/edit?algorithmId=${algorithmId}`,
      name: opts.name,
      renamed,
      syncedCode: code !== null,
      totalSec,
    };
    console.log(JSON.stringify(out, null, 2));
  } finally {
    await browser.close();
  }
}

async function cmdExport(opts) {
  const mark = makeTimer();
  const id = opts.id || opts.backtestId;
  const outDir = opts.out;
  if (!id || !outDir) throw new Error('export requires --id <backtestId> --out <dir>');
  const summary = await exportBacktestData(id, outDir, mark);
  const totalSec = mark('Total wall-clock time');
  console.log(JSON.stringify({ totalSec, ...summary }, null, 2));
}

async function cmdSweep(opts) {
  const mark = makeTimer();
  const editorUrl = resolveEditorUrl(opts);
  if (!opts.param || !opts.values) throw new Error('sweep requires --param and --values');
  const values = String(opts.values).split(',').map(s => s.trim()).filter(Boolean);
  const { browser, context } = await launchSession();
  mark('Launched headless Chrome');

  try {
    const page = await context.newPage();
    await openEditor(page, editorUrl, mark);
    await updateSettings(page, { start: opts.start, end: opts.end, capital: opts.capital, frequency: opts.frequency }, mark);

    const originalCode = await page.evaluate(() => window.ace.edit(document.querySelector('.ace_editor')).getValue());
    const baseCode = opts.code ? fs.readFileSync(opts.code, 'utf8') : originalCode;
    const runs = [];

    for (const val of values) {
      const modCode = replaceParam(baseCode, opts.param, val);
      let submitted = null;
      for (let attempt = 1; attempt <= 5; attempt++) {
        if (!page.url().includes('/algorithm/index/edit')) {
          await openEditor(page, editorUrl, mark);
          await updateSettings(page, { start: opts.start, end: opts.end, capital: opts.capital, frequency: opts.frequency }, mark);
        }
        await setCodeAndSave(page, modCode, mark);
        try {
          submitted = await submitRunBacktest(context, page, mark, opts['no-points']);
          break;
        } catch (err) {
          if (err.message === 'POINTS_REQUIRED') throw err;
          const toast = await page.evaluate(() => document.body?.innerText?.slice(0, 400) || '');
          if (/并发|同时运行|上限|排队/.test(toast)) {
            mark(`Concurrent limit hit for ${opts.param}=${val} (attempt ${attempt}), waiting 20s`);
            await page.waitForTimeout(20000);
          } else {
            throw err;
          }
        }
      }
      if (!submitted) throw new Error(`Failed to submit ${opts.param}=${val}`);
      runs.push({
        label: `${opts.param}=${val}`,
        value: val,
        backtestId: submitted.backtestId,
        url: `https://www.joinquant.com/algorithm/backtest/detail?backtestId=${submitted.backtestId}`,
      });
    }

    // Restore original code & save
    if (!page.url().includes('/algorithm/index/edit')) {
      await openEditor(page, editorUrl, mark);
    }
    await setCodeAndSave(page, originalCode, mark);
    mark('Restored original strategy code');

    const wait = !opts['no-wait'];
    const timeoutSec = Number(opts.timeout || 600);
    if (wait) {
      await Promise.all(runs.map(async r => {
        Object.assign(r, await readMetrics(r.backtestId, { wait: true, timeoutSec }, mark));
      }));
    }

    const totalSec = mark('Total wall-clock time');
    const out = { param: opts.param, totalSec, runs };
    if (opts.json) fs.writeFileSync(opts.json, JSON.stringify(out, null, 2));
    console.log(wait ? formatMarkdownTable(runs, opts.param) : JSON.stringify(out, null, 2));
  } finally {
    await browser.close();
  }
}

async function cmdMetrics(opts) {
  const mark = makeTimer();
  if (!opts.ids) throw new Error('metrics requires --ids <id1,id2,...>');
  const ids = String(opts.ids).split(',').map(s => s.trim()).filter(Boolean);
  const rows = await Promise.all(ids.map(async id => ({
    label: id.slice(0, 8),
    ...await readMetrics(id, { wait: !!opts.wait, timeoutSec: Number(opts.timeout || 600) }, mark),
  })));
  const totalSec = mark('Total wall-clock time');
  if (opts.json) fs.writeFileSync(opts.json, JSON.stringify({ totalSec, rows }, null, 2));
  console.log(formatMarkdownTable(rows, 'ID'));
}

async function cmdList(opts) {
  const mark = makeTimer();
  const limit = Number(opts.limit || 15);
  const url = opts.strategies
    ? 'https://www.joinquant.com/algorithm/index/list'
    : 'https://www.joinquant.com/algorithm/backtest/list';
  const { browser, context } = await launchSession();
  try {
    const page = await context.newPage();
    await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30000 });
    await checkAuthOrCaptcha(page);
    await page.waitForTimeout(2500);
    const items = await page.evaluate((lim) => {
      const rows = [...document.querySelectorAll('table tbody tr, .backtest-item, .algorithm-item')];
      return rows.slice(0, lim).map(tr => ({
        text: tr.innerText.replace(/\s+/g, ' ').trim(),
        href: tr.querySelector('a[href*="algorithmId"], a[href*="backtestId"]')?.getAttribute('href') || '',
      }));
    }, limit);
    mark('Fetched list', `${items.length} items`);
    console.log(JSON.stringify(items, null, 2));
  } finally {
    await browser.close();
  }
}

const { cmd, opts } = parseArgs(process.argv.slice(2));
try {
  if (cmd === 'run') await cmdRun(opts);
  else if (cmd === 'sync') await cmdSync(opts);
  else if (cmd === 'create') await cmdCreate(opts);
  else if (cmd === 'export') await cmdExport(opts);
  else if (cmd === 'sweep') await cmdSweep(opts);
  else if (cmd === 'metrics') await cmdMetrics(opts);
  else if (cmd === 'list') await cmdList(opts);
  else {
    console.error('Usage: jq_backtest.mjs <run|sync|create|export|sweep|metrics|list> [options]');
    process.exit(1);
  }
} catch (err) {
  if (err.message !== 'POINTS_REQUIRED') throw err;
  console.error('POINTS_REQUIRED');
  process.exitCode = 4;
}
