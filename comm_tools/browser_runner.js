#!/usr/bin/env node
'use strict';
// Долгоживущий помощник для инструмента browser (34): Playwright/Chromium.
// Общается с Python построчно JSON: {id, cmd, ...} -> {id, ok, result|error}.

const fs = require('fs');
const path = require('path');
const os = require('os');
const readline = require('readline');

function logErr(msg) {
  try { process.stderr.write(String(msg) + '\n'); } catch (e) {}
}

function loadPlaywright() {
  const candidates = [
    process.env.PLAYWRIGHT_MODULE,
    'playwright',
    'playwright-core',
    '/usr/share/nodejs/playwright',
    '/usr/share/nodejs/playwright-core',
    path.join(os.homedir(), '.npm-global', 'lib', 'node_modules', 'playwright'),
  ];
  for (const c of candidates) {
    if (!c) continue;
    try { return require(c); } catch (e) {}
  }
  throw new Error('модуль playwright для Node.js не найден');
}

function findChromium() {
  if (process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE) {
    const p = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE;
    if (fs.existsSync(p)) return p;
  }
  const base = path.join(os.homedir(), '.cache', 'ms-playwright');
  try {
    const dirs = fs.readdirSync(base).filter(d => d.startsWith('chromium-')).sort().reverse();
    for (const d of dirs) {
      for (const rel of ['chrome-linux64/chrome', 'chrome-linux/chrome']) {
        const p = path.join(base, d, rel);
        if (fs.existsSync(p)) return p;
      }
    }
    const hs = fs.readdirSync(base).filter(d => d.startsWith('chromium_headless_shell-')).sort().reverse();
    for (const d of hs) {
      for (const rel of ['chrome-headless-shell-linux64/chrome-headless-shell', 'chrome-linux/headless_shell']) {
        const p = path.join(base, d, rel);
        if (fs.existsSync(p)) return p;
      }
    }
  } catch (e) {}
  return null;
}

let browser = null;
let context = null;
let page = null;
let playwright = null;

function ensureBrowser() {
  if (playwright === null) playwright = loadPlaywright();
}

async function ensurePage() {
  ensureBrowser();
  if (!browser || !browser.isConnected()) {
    const chromium = playwright.chromium;
    const opts = {
      headless: process.env.PLAYWRIGHT_HEADED !== '1',
      args: ['--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu'],
    };
    const exe = findChromium();
    if (exe) opts.executablePath = exe;
    browser = await chromium.launch(opts);
    context = await browser.newContext({
      viewport: { width: 1280, height: 900 },
      acceptDownloads: true,
      locale: 'ru-RU',
      userAgent: 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36',
    });
    context.setDefaultTimeout(15000);
    page = await context.newPage();
  }
  if (!page || page.isClosed()) {
    page = await context.newPage();
  }
  return page;
}

async function pageInfo(p) {
  let title = '';
  try { title = await p.title(); } catch (e) {}
  let url = '';
  try { url = p.url(); } catch (e) {}
  let text = '';
  try {
    text = await p.evaluate(() => (document.body ? (document.body.innerText || '') : ''));
  } catch (e) {}
  return { url, title, text: String(text || '') };
}

async function pageLinks(p, limit) {
  try {
    return await p.evaluate((lim) => {
      const out = [];
      const seen = new Set();
      const anchors = document.querySelectorAll('a[href]');
      for (const a of anchors) {
        const href = a.href || a.getAttribute('href') || '';
        if (!href || href.startsWith('javascript:') || href.startsWith('mailto:') || href.startsWith('#')) continue;
        if (seen.has(href)) continue;
        seen.add(href);
        out.push({ text: (a.innerText || a.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().slice(0, 160), url: href.slice(0, 600) });
        if (out.length >= lim) break;
      }
      return out;
    }, limit || 60);
  } catch (e) { return []; }
}

function safeName(name) {
  const base = path.basename(String(name || 'download.bin')).replace(/[^A-Za-z0-9._ -]/g, '_').slice(0, 150);
  return base && base !== '.' && base !== '..' ? base : 'download.bin';
}

async function handle(msg) {
  const cmd = String(msg.cmd || '').toLowerCase();
  if (cmd === 'status') {
    let alive = false;
    try { alive = !!(browser && browser.isConnected()); } catch (e) {}
    const exe = findChromium();
    let modOk = false;
    try { ensureBrowser(); modOk = true; } catch (e) {}
    return {
      playwright_module: modOk,
      chromium_executable: exe,
      browser_connected: alive,
      has_page: !!(page && !page.isClosed()),
      url: page && !page.isClosed() ? page.url() : null,
      title: page && !page.isClosed() ? await page.title().catch(() => '') : null,
    };
  }
  if (cmd === 'close') {
    try { if (browser) await browser.close(); } catch (e) {}
    browser = null; context = null; page = null;
    return { closed: true };
  }
  const p = await ensurePage();
  if (cmd === 'open') {
    const timeout = Number(msg.timeout || 20000);
    await p.goto(String(msg.url), { waitUntil: msg.wait_until || 'domcontentloaded', timeout });
    try { await p.waitForTimeout(Number(msg.wait_ms || 300)); } catch (e) {}
    const info = await pageInfo(p);
    const links = msg.links === false ? [] : await pageLinks(p, Number(msg.links_limit || 40));
    return { url: info.url, title: info.title, text: info.text, links };
  }
  if (cmd === 'text' || cmd === 'page') {
    const info = await pageInfo(p);
    const links = msg.links ? await pageLinks(p, Number(msg.links_limit || 60)) : [];
    return { url: info.url, title: info.title, text: info.text, links };
  }
  if (cmd === 'links') {
    return { url: p.url(), links: await pageLinks(p, Number(msg.limit || 80)) };
  }
  if (cmd === 'find') {
    const text = String(msg.text || '');
    const selector = msg.selector ? String(msg.selector) : null;
    if (!text && !selector) throw new Error('не указан text или selector для поиска');
    if (selector) {
      const loc = p.locator(selector);
      const count = await loc.count();
      const items = [];
      for (let i = 0; i < Math.min(count, 30); i++) {
        const el = loc.nth(i);
        let t = '';
        try { t = (await el.innerText({ timeout: 2000 })).slice(0, 300); } catch (e) {}
        items.push({ index: i, text: t });
      }
      return { selector, count, items, url: p.url(), title: await p.title().catch(() => '') };
    }
    const res = await p.evaluate(({ needle, caseSensitive }) => {
      const body = document.body ? (document.body.innerText || '') : '';
      const hay = caseSensitive ? body : body.toLowerCase();
      const nd = caseSensitive ? needle : needle.toLowerCase();
      const matches = [];
      let idx = 0;
      while (matches.length < 25) {
        const at = hay.indexOf(nd, idx);
        if (at === -1) break;
        const start = Math.max(0, at - 120);
        const end = Math.min(body.length, at + needle.length + 180);
        matches.push({ index: at, snippet: body.slice(start, end).replace(/\s+/g, ' ').trim() });
        idx = at + Math.max(1, nd.length);
      }
      return { count: matches.length, matches };
    }, { needle: text, caseSensitive: !!msg.case_sensitive });
    return { text, ...res, url: p.url(), title: await p.title().catch(() => '') };
  }
  if (cmd === 'click') {
    const timeout = Number(msg.timeout || 15000);
    const selector = msg.selector ? String(msg.selector) : null;
    const text = msg.text ? String(msg.text) : null;
    let loc = null;
    if (selector) {
      loc = p.locator(selector).first();
    } else if (text) {
      loc = p.getByText(text, { exact: false }).first();
    } else {
      throw new Error('укажите selector или text для клика');
    }
    await loc.click({ timeout });
    try { await p.waitForLoadState('domcontentloaded', { timeout: 5000 }); } catch (e) {}
    try { await p.waitForTimeout(Number(msg.wait_ms || 400)); } catch (e) {}
    const info = await pageInfo(p);
    return { clicked: selector || text, url: info.url, title: info.title, text: info.text.slice(0, 4000) };
  }
  if (cmd === 'fill') {
    const fields = Array.isArray(msg.fields) ? msg.fields : [];
    if (!fields.length) throw new Error('не указаны поля формы (fields)');
    const filled = [];
    const timeout = Number(msg.timeout || 10000);
    for (const f of fields) {
      if (!f || typeof f !== 'object') continue;
      const value = f.value === undefined || f.value === null ? '' : String(f.value);
      let loc = null;
      if (f.selector) loc = p.locator(String(f.selector)).first();
      else if (f.name) loc = p.locator(`[name="${String(f.name).replace(/"/g, '\\"')}"]`).first();
      else if (f.label) loc = p.getByLabel(String(f.label), { exact: false }).first();
      else if (f.placeholder) loc = p.getByPlaceholder(String(f.placeholder), { exact: false }).first();
      else continue;
      let tag = '';
      try { tag = await loc.evaluate(el => (el.tagName || '').toLowerCase(), { timeout: 1000 }); } catch (e) {}
      if (tag === 'select') await loc.selectOption(value, { timeout });
      else {
        await loc.fill(value, { timeout });
      }
      filled.push(f.selector || f.name || f.label || f.placeholder);
    }
    let submitted = null;
    if (msg.submit) {
      if (typeof msg.submit === 'string') {
        const sub = msg.submit;
        let sloc;
        if (sub.startsWith('css=') || sub.startsWith('#') || sub.startsWith('.')) sloc = p.locator(sub.replace(/^css=/, '')).first();
        else sloc = p.locator(`button[type="submit"], input[type="submit"], button:has-text("${sub.replace(/"/g, '\\"')}")`).first();
        await sloc.click({ timeout });
        submitted = sub;
      } else {
        const sloc = p.locator('button[type="submit"], input[type="submit"], button:not([type])').first();
        await sloc.click({ timeout });
        submitted = 'submit';
      }
      try { await p.waitForLoadState('domcontentloaded', { timeout: 5000 }); } catch (e) {}
      try { await p.waitForTimeout(Number(msg.wait_ms || 500)); } catch (e) {}
    }
    const info = await pageInfo(p);
    return { filled, submitted, url: info.url, title: info.title, text: info.text.slice(0, 4000) };
  }
  if (cmd === 'download') {
    const saveDir = String(msg.save_dir || '');
    if (!saveDir) throw new Error('не указана папка сохранения');
    fs.mkdirSync(saveDir, { recursive: true });
    const timeout = Number(msg.timeout || 30000);
    let suggested = safeName(msg.filename || 'download.bin');
    let savedTo = '';
    if (msg.selector) {
      const loc = p.locator(String(msg.selector)).first();
      const [download] = await Promise.all([
        p.waitForEvent('download', { timeout }),
        loc.click({ timeout }),
      ]);
      suggested = safeName(msg.filename || download.suggestedFilename() || suggested);
      savedTo = path.join(saveDir, suggested);
      await download.saveAs(savedTo);
    } else if (msg.url) {
      const resp = await context.request.get(String(msg.url), { timeout });
      if (!resp.ok()) throw new Error(`HTTP ${resp.status()} при скачивании ${msg.url}`);
      const cd = resp.headers()['content-disposition'] || '';
      let name = msg.filename;
      if (!name) {
        const m = /filename\*?=(?:UTF-8''|")?([^";]+)/i.exec(cd);
        if (m) { try { name = decodeURIComponent(m[1]); } catch (e) { name = m[1]; } }
      }
      if (!name) {
        try { name = path.basename(new URL(String(msg.url)).pathname) || 'download.bin'; } catch (e) { name = 'download.bin'; }
      }
      suggested = safeName(name);
      savedTo = path.join(saveDir, suggested);
      const buf = await resp.body();
      fs.writeFileSync(savedTo, buf);
    } else {
      throw new Error('укажите selector ссылки/кнопки или url для скачивания');
    }
    let size = 0;
    try { size = fs.statSync(savedTo).size; } catch (e) {}
    return { saved_to: savedTo, filename: path.basename(savedTo), size, url: p.url() };
  }
  if (cmd === 'screenshot') {
    const out = String(msg.path || '');
    if (!out) throw new Error('не указан путь для скриншота');
    fs.mkdirSync(path.dirname(out), { recursive: true });
    await p.screenshot({ path: out, fullPage: !!msg.full_page });
    const size = fs.statSync(out).size;
    return { path: out, size, url: p.url(), title: await p.title().catch(() => '') };
  }
  if (cmd === 'back') { await p.goBack({ waitUntil: 'domcontentloaded', timeout: Number(msg.timeout || 15000) }); const i = await pageInfo(p); return { url: i.url, title: i.title, text: i.text.slice(0, 4000) }; }
  if (cmd === 'forward') { await p.goForward({ waitUntil: 'domcontentloaded', timeout: Number(msg.timeout || 15000) }); const i = await pageInfo(p); return { url: i.url, title: i.title, text: i.text.slice(0, 4000) }; }
  if (cmd === 'reload') { await p.reload({ waitUntil: 'domcontentloaded', timeout: Number(msg.timeout || 15000) }); const i = await pageInfo(p); return { url: i.url, title: i.title, text: i.text.slice(0, 4000) }; }
  throw new Error('неизвестная команда browser: ' + cmd);
}

async function main() {
  const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  rl.on('line', async (line) => {
    const s = line.trim();
    if (!s) return;
    let msg;
    try { msg = JSON.parse(s); } catch (e) { process.stdout.write(JSON.stringify({ id: null, ok: false, error: 'некорректный JSON' }) + '\n'); return; }
    const id = msg.id;
    try {
      const result = await handle(msg);
      process.stdout.write(JSON.stringify({ id, ok: true, result }) + '\n');
    } catch (e) {
      process.stdout.write(JSON.stringify({ id, ok: false, error: String((e && e.message) || e) }) + '\n');
    }
    if (String(msg.cmd || '').toLowerCase() === 'close') {
      setTimeout(() => process.exit(0), 50);
    }
  });
  rl.on('close', () => { process.exit(0); });
}

process.on('unhandledRejection', (e) => { logErr('unhandledRejection: ' + ((e && e.stack) || e)); });
process.on('uncaughtException', (e) => { logErr('uncaughtException: ' + ((e && e.stack) || e)); });

main().catch((e) => { logErr(e && e.stack || e); process.exit(1); });
