#!/usr/bin/env node
/**
 * Standalone AGY Scope — CDP Titlebar Companion.
 * Runs independently of Antigravity QA.exe:
 *   - Connects to Antigravity Insiders via CDP (DevToolsActivePort / 127.0.0.1:9229)
 *   - Reads the active session title directly from the Antigravity DOM
 *   - Computes context budget, cache hit %, and session cost from transcript.jsonl
 *   - Mounts a compact pill + click-to-toggle popover next to "Open IDE"
 *
 * Usage:
 *   node titlebar_companion.mjs [--setup-cdp] [--once]
 */

import { execFile } from 'node:child_process';
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';

const CANDIDATE_PORTS = [9229, 9222, 9223];
const TAIL_BYTES = 256 * 1024;
const WARN_TOKENS = 120_000;
const URGENT_TOKENS = 160_000;
const GAP_RISK_SECONDS = 40;
const VALID_CONV_ID_RE = /^[a-zA-Z0-9_-]+$/;

const PRICING_TIERS = [
  { needles: ['flash-lite', 'flash_lite'], inputPer1M: 0.1, cachedPer1M: 0.025, outputPer1M: 0.4 },
  { needles: ['3.8-flash', 'gemini-3.8-flash'], inputPer1M: 0.75, cachedPer1M: 0.075, outputPer1M: 3.75 },
  { needles: ['flash'], inputPer1M: 0.3, cachedPer1M: 0.075, outputPer1M: 2.5 },
  { needles: ['carbon', 'argon'], inputPer1M: 4.0, cachedPer1M: 0.2, outputPer1M: 20.0 },
  { needles: ['neon'], inputPer1M: 3.0, cachedPer1M: 0.15, outputPer1M: 15.0 },
  { needles: ['hydrogen'], inputPer1M: 1.5, cachedPer1M: 0.075, outputPer1M: 7.5 },
  {
    needles: ['pro', 'gemini-4', 'gemini-3', 'gemini-2.5'],
    inputPer1M: 1.25,
    cachedPer1M: 0.3125,
    outputPer1M: 10.0,
  },
  { needles: ['opus'], inputPer1M: 15.0, cachedPer1M: 1.5, outputPer1M: 75.0 },
  { needles: ['sonnet', 'claude'], inputPer1M: 3.0, cachedPer1M: 0.3, outputPer1M: 15.0 },
  { needles: ['gpt', 'o1', 'o3', 'o4'], inputPer1M: 2.5, cachedPer1M: 1.25, outputPer1M: 10.0 },
];
const DEFAULT_RATES = { inputPer1M: 1.5, cachedPer1M: 0.075, outputPer1M: 7.5 };
const PB_TITLE_RE = /\btitle:\s*"((?:[^"\\]|\\.)*)"/;

function resolveRates(model) {
  const m = String(model || '').toLowerCase();
  return PRICING_TIERS.find((t) => t.needles.some((n) => m.includes(n))) || DEFAULT_RATES;
}

function cacheMinFloorForModel(model) {
  const m = String(model || '').toLowerCase();
  if (['hydrogen', 'carbon', 'argon', 'neon', 'gemini-4', 'gemini-3'].some((k) => m.includes(k))) {
    return 4096;
  }
  if (m.includes('gemini-2.5')) {
    return 2048;
  }
  return 15000;
}

function compactionCeilingForModel(model) {
  const m = String(model || '').toLowerCase();
  if (['flash-lite', 'flash_lite', 'flash'].some((k) => m.includes(k))) {
    return 128_000;
  }
  if (['opus', 'sonnet', 'claude', 'gpt', 'o1', 'o3', 'o4'].some((k) => m.includes(k))) {
    return 200_000;
  }
  if (m.includes('argon')) {
    return 1_048_576;
  }
  if (['hydrogen', 'carbon', 'neon', 'pro', 'gemini-4', 'gemini-3', 'gemini-2.5'].some((k) => m.includes(k))) {
    return 512_000;
  }
  return 200_000;
}

function resolveBrainDir() {
  if (process.env.AGY_BRAIN_DIR && fs.existsSync(process.env.AGY_BRAIN_DIR)) {
    return process.env.AGY_BRAIN_DIR;
  }
  const home = os.homedir();
  const distro = process.env.WSL_DISTRO_NAME || 'Ubuntu';
  const wslUser = process.env.WSL_USER || process.env.USER || path.basename(home);
  const candidates =
    process.platform === 'win32'
      ? [
          path.join('\\\\wsl.localhost', distro, 'home', wslUser, '.gemini', 'antigravity-insiders', 'brain'),
          path.join('\\\\wsl.localhost', distro, 'home', wslUser, '.gemini', 'antigravity', 'brain'),
          path.join(home, '.gemini', 'antigravity-insiders', 'brain'),
          path.join(home, '.gemini', 'antigravity', 'brain'),
        ]
      : [
          path.join(home, '.gemini', 'antigravity-insiders', 'brain'),
          path.join(home, '.gemini', 'antigravity', 'brain'),
        ];
  return candidates.find((d) => fs.existsSync(d)) || candidates[0];
}

function resolveCompanionStateDir() {
  if (process.env.AGY_COMPANION_DIR) {
    return process.env.AGY_COMPANION_DIR;
  }
  if (process.platform !== 'win32' && process.env.ANTIGRAVITY_HOME) {
    return process.env.ANTIGRAVITY_HOME;
  }
  const brainDir = resolveBrainDir();
  if (brainDir) {
    return path.dirname(brainDir);
  }
  return path.join(os.homedir(), '.gemini', 'antigravity-insiders');
}

const STATE_DIR = resolveCompanionStateDir();
const PID_FILE = path.join(STATE_DIR, 'agy-scope-titlebar.pid');

function extractConvIdFromUrl(urlStr) {
  if (!urlStr) return '';
  try {
    const u = new URL(String(urlStr));
    const m = /^\/c\/([a-zA-Z0-9_-]+)/.exec(u.pathname || '');
    return m && m[1] && VALID_CONV_ID_RE.test(m[1]) ? m[1] : '';
  } catch {
    return '';
  }
}

function extractTitleHints(windowTitle) {
  if (!windowTitle) return [];
  const cleaned = windowTitle
    .replace(/\s*(?:\(|\[)WSL:[^)\]]*(?:\)|\])\s*$/i, '')
    .replace(/\s*-\s*Antigravity(?:\s*-\s*Insiders)?\s*$/i, '');
  return cleaned
    .split(/\s+[—\-|\/]\s+|\s+-\s+/)
    .map((s) => s.trim().toLowerCase())
    .filter((s) => s.length >= 2 && s !== 'antigravity' && s !== 'insiders');
}

function titleMatchesWindow(titleLow, fullWindowLow, hints) {
  if (!titleLow || titleLow.length < 4) return false;
  if (fullWindowLow.includes(titleLow) || hints.includes(titleLow)) return true;
  for (const h of hints) {
    const stripped = h.replace(/(?:\.\.\.|…)+$/, '').trim();
    if (stripped.length >= 8 && titleLow.startsWith(stripped)) return true;
  }
  return false;
}

async function readHeadAndTailAsync(filePath) {
  const fh = await fsp.open(filePath, 'r');
  try {
    const st = await fh.stat();
    const size = st.size;
    if (size === 0) return { head: '', tail: '', mtimeMs: st.mtimeMs };
    const headLen = Math.min(size, 8192);
    const headBuf = Buffer.alloc(headLen);
    await fh.read(headBuf, 0, headLen, 0);
    if (size <= TAIL_BYTES) {
      const fullBuf = Buffer.alloc(size);
      await fh.read(fullBuf, 0, size, 0);
      return { head: headBuf.toString('utf8'), tail: fullBuf.toString('utf8'), mtimeMs: st.mtimeMs };
    }
    const tailBuf = Buffer.alloc(TAIL_BYTES);
    await fh.read(tailBuf, 0, TAIL_BYTES, size - TAIL_BYTES);
    const tailStr = tailBuf.toString('utf8');
    const nl = tailStr.indexOf('\n');
    return {
      head: headBuf.toString('utf8'),
      tail: nl >= 0 ? tailStr.slice(nl + 1) : tailStr,
      mtimeMs: st.mtimeMs,
    };
  } finally {
    await fh.close();
  }
}

function extractTitleFromHead(headText) {
  for (const raw of headText.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line) continue;
    try {
      const obj = JSON.parse(line);
      if (obj.type === 'USER_INPUT' || obj.type === 'USER_EXPLICIT') {
        const txt = typeof obj.content === 'string' ? obj.content : typeof obj.text === 'string' ? obj.text : '';
        const cleaned = txt.replace(/<\/?USER_REQUEST>/g, '').replace(/\s+/g, ' ').trim();
        if (cleaned) return cleaned.length > 48 ? `${cleaned.slice(0, 45)}...` : cleaned;
      }
    } catch {
      // ignore
    }
  }
  return 'Active Session';
}

async function readAnnotationTitleAsync(brainDir, convId) {
  if (!convId || !VALID_CONV_ID_RE.test(convId)) {
    return { title: '', annMtimeMs: 0 };
  }
  const rootDir = path.dirname(brainDir);
  const annDir = path.join(rootDir, 'annotations');
  const annPath = path.join(annDir, `${convId}.pbtxt`);
  try {
    const dirSt = await fsp.lstat(annDir);
    const st = await fsp.lstat(annPath);
    if (dirSt.isSymbolicLink() || st.isSymbolicLink() || !st.isFile()) {
      return { title: '', annMtimeMs: 0 };
    }
    const [realAnnDir, realAnnPath] = await Promise.all([fsp.realpath(annDir), fsp.realpath(annPath)]);
    if (!realAnnPath.startsWith(`${realAnnDir}${path.sep}`)) {
      return { title: '', annMtimeMs: 0 };
    }
    const raw = await fsp.readFile(realAnnPath, 'utf8');
    const match = PB_TITLE_RE.exec(raw);
    const title = match && match[1] ? match[1].replace(/\\"/g, '"').trim() : '';
    return { title, annMtimeMs: st.mtimeMs };
  } catch {
    return { title: '', annMtimeMs: 0 };
  }
}

const parsedSnapshotCache = new Map();

async function loadActiveSnapshotAsync(windowTitle, preferredConvId = '') {
  const brainDir = resolveBrainDir();
  let entries = [];
  let realBrainDir = '';
  try {
    const brainSt = await fsp.lstat(brainDir);
    if (brainSt.isSymbolicLink() || !brainSt.isDirectory()) {
      return { found: false, title: 'No active transcript', mtimeMs: 0, alerts: [] };
    }
    realBrainDir = await fsp.realpath(brainDir);
    entries = await fsp.readdir(realBrainDir);
  } catch {
    return { found: false, title: 'No active transcript', mtimeMs: 0, alerts: [] };
  }

  const transcripts = [];
  await Promise.all(
    entries.map(async (convId) => {
      if (!convId || !VALID_CONV_ID_RE.test(convId)) return;
      const convDir = path.join(realBrainDir, convId);
      const sgDir = path.join(convDir, '.system_generated');
      const logsDir = path.join(sgDir, 'logs');
      const fp = path.join(logsDir, 'transcript.jsonl');
      try {
        const [cSt, sgSt, lSt, fSt] = await Promise.all([
          fsp.lstat(convDir),
          fsp.lstat(sgDir),
          fsp.lstat(logsDir),
          fsp.lstat(fp),
        ]);
        if (
          cSt.isSymbolicLink()
          || sgSt.isSymbolicLink()
          || lSt.isSymbolicLink()
          || fSt.isSymbolicLink()
          || !fSt.isFile()
          || fSt.size === 0
        ) {
          return;
        }
        const realFp = await fsp.realpath(fp);
        if (!realFp.startsWith(`${realBrainDir}${path.sep}`)) return;
        transcripts.push({ convId, fp: realFp, mtimeMs: fSt.mtimeMs });
      } catch {
        // skip
      }
    })
  );

  if (transcripts.length === 0) {
    return { found: false, title: 'No active transcript', mtimeMs: 0, alerts: [] };
  }

  transcripts.sort((a, b) => b.mtimeMs - a.mtimeMs);
  const hints = extractTitleHints(windowTitle);
  const fullWindowLow = String(windowTitle || '').toLowerCase();

  let chosen = null;
  let chosenData = null;
  let chosenAnn = { title: '', annMtimeMs: 0 };

  if (preferredConvId && VALID_CONV_ID_RE.test(preferredConvId)) {
    chosen = transcripts.find((t) => t.convId === preferredConvId) || null;
    if (!chosen) {
      return {
        found: false,
        conversationId: preferredConvId,
        title: hints[0] || 'New Chat',
        mtimeMs: 0,
        alerts: [],
      };
    }
  }

  if (!chosen) {
    chosen = transcripts[0];
    // Match top recent transcripts against active window title (checking renamed annotations first)
    for (const item of transcripts.slice(0, 12)) {
      try {
        const ann = await readAnnotationTitleAsync(brainDir, item.convId);
        if (ann.title && titleMatchesWindow(ann.title.toLowerCase(), fullWindowLow, hints)) {
          chosen = item;
          chosenAnn = ann;
          break;
        }
        const data = await readHeadAndTailAsync(item.fp);
        const t = extractTitleFromHead(data.head).toLowerCase();
        if (titleMatchesWindow(t, fullWindowLow, hints)) {
          chosen = item;
          chosenData = data;
          chosenAnn = ann;
          break;
        }
      } catch {
        // skip
      }
    }
  }

  if (!chosenAnn.title && !chosenAnn.annMtimeMs) {
    chosenAnn = await readAnnotationTitleAsync(brainDir, chosen.convId);
  }
  const cacheKey = `${chosen.fp}:${chosen.mtimeMs}:${chosenAnn.annMtimeMs}`;
  const cachedSnap = parsedSnapshotCache.get(cacheKey);
  if (cachedSnap) {
    return cachedSnap;
  }

  if (!chosenData) {
    chosenData = await readHeadAndTailAsync(chosen.fp);
  }

  const title = chosenAnn.title || extractTitleFromHead(chosenData.head);
  const plannerNodes = [];
  for (const rawLine of chosenData.tail.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    try {
      const obj = JSON.parse(line);
      if (obj.type === 'PLANNER_RESPONSE') plannerNodes.push(obj);
    } catch {
      // ignore partial line
    }
  }

  if (plannerNodes.length === 0) {
    const emptySnap = { found: false, conversationId: chosen.convId, title, mtimeMs: chosen.mtimeMs, alerts: [] };
    parsedSnapshotCache.set(cacheKey, emptySnap);
    return emptySnap;
  }

  let sessionCostUsd = 0;
  let sessionCacheSavingsUsd = 0;
  let prevTs = null;
  let latestGapSec = null;
  let latestTps = null;
  let zeroCacheStreak = 0;

  for (const pn of plannerNodes) {
    const model = String(pn.model || 'Unknown');
    const inp = Math.max(0, Number(pn.input_tokens || 0));
    const cached = Math.max(0, Number(pn.cache_read_tokens || 0));
    const out = Math.max(0, Number(pn.output_tokens || 0));
    const r = resolveRates(model);
    sessionCostUsd += (inp * r.inputPer1M + cached * r.cachedPer1M + out * r.outputPer1M) / 1_000_000;
    sessionCacheSavingsUsd += (cached * Math.max(0, r.inputPer1M - r.cachedPer1M)) / 1_000_000;

    if (cached === 0 && inp + cached >= cacheMinFloorForModel(model)) zeroCacheStreak++;
    else if (cached > 0) zeroCacheStreak = 0;

    const curCreated = pn.created_at || pn.createdAt;
    const curTs = curCreated ? Date.parse(curCreated) : NaN;
    if (Number.isFinite(curTs) && prevTs !== null && curTs >= prevTs) {
      latestGapSec = Math.round(((curTs - prevTs) / 1000) * 10) / 10;
    }
    if (Number.isFinite(curTs)) prevTs = curTs;

    let durMs = Number(pn.duration_ms || 0);
    if (!(durMs > 0) && Number.isFinite(curTs)) {
      const endCreated = pn.completed_at || pn.completedAt || pn.updated_at || pn.updatedAt;
      const endTs = endCreated ? Date.parse(endCreated) : NaN;
      if (Number.isFinite(endTs) && endTs > curTs) {
        durMs = endTs - curTs;
      }
    }
    if (durMs > 0 && out > 0) {
      latestTps = Math.round((out / (durMs / 1000)) * 10) / 10;
    }
  }

  const latest = plannerNodes[plannerNodes.length - 1];
  const model = String(latest.model || 'Unknown');
  const inp = Math.max(0, Number(latest.input_tokens || 0));
  const cached = Math.max(0, Number(latest.cache_read_tokens || 0));
  const totalContextTokens = inp + cached;
  const compactionCeiling = compactionCeilingForModel(model);
  const warnTokens = compactionCeiling === 200_000 ? WARN_TOKENS : Math.round(compactionCeiling * 0.6);
  const urgentTokens = compactionCeiling === 200_000 ? URGENT_TOKENS : Math.round(compactionCeiling * 0.8);
  const contextPct = Math.min(100, Math.round((totalContextTokens / Math.max(1, compactionCeiling)) * 100));
  const cacheHitPct = totalContextTokens > 0 ? Math.round((cached / totalContextTokens) * 1000) / 10 : 0;

  let cacheWarmth = 'Warm';
  const latestTsMs = latest.created_at ? Date.parse(latest.created_at) : NaN;
  if (Number.isFinite(latestTsMs)) {
    const elapsedSec = Math.max(0, Math.floor((Date.now() - latestTsMs) / 1000));
    if (elapsedSec >= 1140) cacheWarmth = 'Expired';
    else if (elapsedSec >= 300) cacheWarmth = 'Cold';
    else if (elapsedSec >= GAP_RISK_SECONDS) cacheWarmth = 'Cooling';
  }

  const alerts = [];
  let status = 'healthy';
  if (totalContextTokens >= urgentTokens) {
    status = 'urgent';
    alerts.push(`Context at ${totalContextTokens.toLocaleString()} tokens — run /compact or handoff now.`);
  } else if (totalContextTokens >= warnTokens) {
    status = 'warn';
    alerts.push(`Context at ${totalContextTokens.toLocaleString()} tokens — plan compaction soon.`);
  }
  if (zeroCacheStreak >= 2) {
    status = 'urgent';
    alerts.push(`Cache-miss streak (${zeroCacheStreak}x).`);
  }
  if (latestGapSec !== null && latestGapSec >= GAP_RISK_SECONDS && totalContextTokens >= 30_000) {
    if (status === 'healthy') status = 'warn';
    alerts.push(`Inter-turn gap ${latestGapSec}s (>= ${GAP_RISK_SECONDS}s TTL risk).`);
  }

  const snap = {
    found: true,
    conversationId: chosen.convId,
    mtimeMs: chosen.mtimeMs,
    title,
    model,
    totalContextTokens,
    compactionCeiling,
    contextPct,
    cacheHitPct,
    cacheWarmth,
    sessionCostUsd,
    sessionCacheSavingsUsd,
    latestTps,
    gapSeconds: latestGapSec,
    status,
    alerts,
  };
  if (parsedSnapshotCache.size > 24) parsedSnapshotCache.clear();
  parsedSnapshotCache.set(cacheKey, snap);
  return snap;
}

function httpGetJsonAsync(url, timeoutMs = 900) {
  return new Promise((resolve) => {
    const req = http.get(url, { timeout: timeoutMs }, (res) => {
      if (res.statusCode !== 200) {
        res.resume();
        resolve(null);
        return;
      }
      let raw = '';
      res.setEncoding('utf8');
      res.on('data', (c) => (raw += c));
      res.on('end', () => {
        try {
          resolve(JSON.parse(raw));
        } catch {
          resolve(null);
        }
      });
    });
    req.on('error', () => resolve(null));
    req.on('timeout', () => {
      req.destroy();
      resolve(null);
    });
  });
}

async function readWindowsDevToolsPortAsync() {
  if (process.platform === 'win32' && process.env.APPDATA) {
    for (const app of ['Antigravity - Insiders', 'Antigravity']) {
      const fp = path.join(process.env.APPDATA, app, 'DevToolsActivePort');
      try {
        const raw = await fsp.readFile(fp, 'utf8');
        const port = Number(raw.split(/\r?\n/)[0]?.trim() || '');
        if (Number.isInteger(port) && port > 0 && port < 65536) return port;
      } catch {
        // ignore
      }
    }
  }
  try {
    const usersDir = '/mnt/c/Users';
    const users = await fsp.readdir(usersDir);
    for (const u of users) {
      for (const app of ['Antigravity - Insiders', 'Antigravity']) {
        const fp = path.join(usersDir, u, 'AppData', 'Roaming', app, 'DevToolsActivePort');
        try {
          const raw = await fsp.readFile(fp, 'utf8');
          const port = Number(raw.split(/\r?\n/)[0]?.trim() || '');
          if (Number.isInteger(port) && port > 0 && port < 65536) return port;
        } catch {
          // ignore
        }
      }
    }
  } catch {
    // ignore
  }
  return null;
}

function buildInjectScript(snap) {
  return `(() => {
    const snap = ${JSON.stringify(snap)};
    const STYLE_ID = 'agy-scope-titlebar-style';
    const PILL_ID = 'agy-scope-titlebar-pill';
    const POP_ID = 'agy-scope-titlebar-popover';

    if (!document.getElementById(STYLE_ID)) {
      const style = document.createElement('style');
      style.id = STYLE_ID;
      style.textContent = \`
        #\${PILL_ID} {
          display: inline-flex; align-items: center; gap: 6px;
          height: 24px; margin: 0 6px; padding: 0 10px;
          border-radius: 999px; border: 1px solid rgba(255,255,255,0.14);
          background: rgba(24,27,34,0.92); color: #e5e7eb;
          font-family: 'Segoe UI', -apple-system, sans-serif;
          font-size: 11.5px; font-weight: 500; line-height: 1;
          white-space: nowrap; cursor: pointer;
          -webkit-app-region: no-drag; user-select: none;
        }
        #\${PILL_ID}:hover { background: rgba(36,41,52,0.98); border-color: rgba(255,255,255,0.28); }
        #\${PILL_ID} .agy-scope-dot { width: 7px; height: 7px; border-radius: 50%; background: #22c55e; }
        #\${PILL_ID}.warn .agy-scope-dot { background: #f59e0b; }
        #\${PILL_ID}.urgent .agy-scope-dot { background: #ef4444; }
        #\${POP_ID} {
          position: fixed; top: 38px; right: 140px; width: 340px; z-index: 999999;
          padding: 12px; border-radius: 12px; border: 1px solid rgba(255,255,255,0.14);
          background: rgba(18,21,28,0.97); backdrop-filter: blur(16px); color: #e5e7eb;
          box-shadow: 0 12px 34px rgba(0,0,0,0.55); font-family: 'Segoe UI', sans-serif;
          font-size: 12px; -webkit-app-region: no-drag;
        }
        #\${POP_ID}.hidden { display: none; }
        #\${POP_ID} .cg-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; margin-top: 10px; }
        #\${POP_ID} .cg-card { background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.07); border-radius: 8px; padding: 6px 8px; }
        #\${POP_ID} .cg-label { font-size: 10px; color: #9ca3af; display: block; }
        #\${POP_ID} .cg-val { font-size: 12px; font-weight: 600; color: #f3f4f6; }
        #\${POP_ID} .cg-bar { height: 6px; border-radius: 999px; background: rgba(255,255,255,0.09); overflow: hidden; margin-top: 6px; }
        #\${POP_ID} .cg-fill { height: 100%; background: #22c55e; }
        #\${POP_ID} .cg-fill.warn { background: #f59e0b; }
        #\${POP_ID} .cg-fill.urgent { background: #ef4444; }
        #\${POP_ID} .cg-alert { font-size: 11px; padding: 5px 8px; border-radius: 6px; background: rgba(245,158,11,0.14); color: #fde68a; margin-top: 6px; }
      \`;
      document.head.appendChild(style);
    }

    const anchor = Array.from(document.querySelectorAll('button, [role="button"]'))
      .find((b) => (b.textContent || '').includes('Open IDE'));
    let pill = document.getElementById(PILL_ID);
    if (!pill) {
      if (!anchor || !anchor.parentElement) return { mounted: false, title: document.title };
      pill = document.createElement('button');
      pill.id = PILL_ID;
      pill.type = 'button';
      const dotSpan = document.createElement('span');
      dotSpan.className = 'agy-scope-dot';
      const txtSpan = document.createElement('span');
      txtSpan.className = 'agy-scope-txt';
      pill.appendChild(dotSpan);
      pill.appendChild(txtSpan);
      anchor.parentElement.insertBefore(pill, anchor);

      let pop = document.getElementById(POP_ID);
      if (!pop) {
        pop = document.createElement('div');
        pop.id = POP_ID;
        pop.className = 'hidden';
        document.body.appendChild(pop);
      }
      pill.addEventListener('click', (e) => {
        e.stopPropagation();
        const r = pill.getBoundingClientRect();
        pop.style.top = Math.round(r.bottom + 6) + 'px';
        pop.style.right = Math.max(12, Math.round(window.innerWidth - r.right)) + 'px';
        pop.classList.toggle('hidden');
      });
      document.addEventListener('click', (e) => {
        if (!pop.contains(e.target) && !pill.contains(e.target)) pop.classList.add('hidden');
      });
    }

    pill.classList.remove('healthy', 'warn', 'urgent');
    pill.classList.add(snap.status || 'healthy');
    const fmtK = (n) => (n >= 1000 ? Math.round(n / 1000) + 'K' : String(n || 0));
    const txt = pill.querySelector('.agy-scope-txt');
    if (txt) {
      txt.textContent = snap.found
        ? fmtK(snap.totalContextTokens) + '/' + fmtK(snap.compactionCeiling) + ' (' + snap.contextPct + '%) · ' + Math.round(snap.cacheHitPct) + '% ' + (snap.cacheWarmth || 'Warm') + ' · $' + Number(snap.sessionCostUsd || 0).toFixed(2)
        : 'AGY · No transcript';
    }
    const pop = document.getElementById(POP_ID);
    if (pop && snap.found) {
      const pct = Math.min(100, Math.max(0, Number(snap.contextPct || 0)));
      const cls = snap.status === 'urgent' ? 'urgent' : snap.status === 'warn' ? 'warn' : '';
      const frag = document.createDocumentFragment();

      const titleEl = document.createElement('div');
      titleEl.style.cssText = 'font-weight:600;font-size:13px';
      titleEl.textContent = String(snap.title || '');
      frag.appendChild(titleEl);

      const modelEl = document.createElement('div');
      modelEl.style.cssText = 'font-size:11px;color:#9ca3af;margin-top:2px';
      modelEl.textContent = String(snap.model || '') + ' · Cache ' + String(snap.cacheWarmth || 'Warm');
      frag.appendChild(modelEl);

      const meterRow = document.createElement('div');
      meterRow.style.cssText = 'display:flex;justify-content:space-between;font-size:11px;margin-top:8px';
      const tokSpan = document.createElement('span');
      tokSpan.textContent = Number(snap.totalContextTokens || 0).toLocaleString() + ' / ' + fmtK(snap.compactionCeiling);
      const pctSpan = document.createElement('span');
      pctSpan.textContent = pct + '%';
      meterRow.appendChild(tokSpan);
      meterRow.appendChild(pctSpan);
      frag.appendChild(meterRow);

      const barEl = document.createElement('div');
      barEl.className = 'cg-bar';
      const fillEl = document.createElement('div');
      fillEl.className = cls ? 'cg-fill ' + cls : 'cg-fill';
      fillEl.style.width = pct + '%';
      barEl.appendChild(fillEl);
      frag.appendChild(barEl);

      const gridEl = document.createElement('div');
      gridEl.className = 'cg-grid';
      const cards = [
        ['Cache Hit', Number(snap.cacheHitPct || 0).toFixed(1) + '% (' + String(snap.cacheWarmth || 'Warm') + ')'],
        ['Session Cost', '$' + Number(snap.sessionCostUsd || 0).toFixed(4)],
        ['Cache Saved', '$' + Number(snap.sessionCacheSavingsUsd || 0).toFixed(4)],
        ['Gap / Speed', (snap.gapSeconds ?? '—') + 's · ' + (snap.latestTps ?? '—') + ' t/s'],
      ];
      for (const [labelText, valText] of cards) {
        const card = document.createElement('div');
        card.className = 'cg-card';
        const lbl = document.createElement('span');
        lbl.className = 'cg-label';
        lbl.textContent = labelText;
        const val = document.createElement('span');
        val.className = 'cg-val';
        val.textContent = valText;
        card.appendChild(lbl);
        card.appendChild(val);
        gridEl.appendChild(card);
      }
      frag.appendChild(gridEl);

      for (const a of snap.alerts || []) {
        const alertEl = document.createElement('div');
        alertEl.className = 'cg-alert';
        alertEl.textContent = String(a);
        frag.appendChild(alertEl);
      }
      pop.replaceChildren(frag);
    } else if (pop && !snap.found) {
      const emptyEl = document.createElement('div');
      emptyEl.style.cssText = 'font-size:12px;color:#9ca3af';
      emptyEl.textContent = (snap.title ? String(snap.title) + ' · ' : '') + 'Waiting for first turn transcript…';
      pop.replaceChildren(emptyEl);
    }
    return { mounted: true, title: document.title, href: window.location.href };
  })()`;
}

function setupCdpShortcuts() {
  const ps = `
$ws = New-Object -ComObject WScript.Shell
$roots = @("$env:APPDATA\\Microsoft\\Windows\\Start Menu\\Programs", "$env:USERPROFILE\\Desktop", "$env:APPDATA\\Microsoft\\Internet Explorer\\Quick Launch\\User Pinned\\TaskBar")
$updated = 0; $total = 0
foreach ($r in $roots) {
  if (!(Test-Path $r)) { continue }
  Get-ChildItem -Path $r -Filter "*Antigravity*.lnk" -Recurse -ErrorAction SilentlyContinue | ForEach-Object {
    if ($_.Name -like "*QA*") { return }
    $total++
    $sc = $ws.CreateShortcut($_.FullName)
    if (($sc.TargetPath -like "*Antigravity - Insiders.exe*" -or $sc.TargetPath -like "*Antigravity.exe*") -and $sc.Arguments -notlike "*--remote-debugging-port*") {
      $sc.Arguments = ("--remote-debugging-port=9229 " + $sc.Arguments).Trim()
      $sc.Save()
      $updated++
    }
  }
}
Write-Output "Updated $updated of $total Antigravity shortcut(s)."
`;
  return new Promise((resolve) => {
    execFile('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', ps], (err, stdout, stderr) => {
      if (err) console.error(stderr || err.message);
      else console.log(stdout.trim());
      resolve();
    });
  });
}

async function listCandidateTargetsAsync() {
  const activePort = await readWindowsDevToolsPortAsync();
  const ports = activePort ? [activePort, ...CANDIDATE_PORTS.filter((p) => p !== activePort)] : CANDIDATE_PORTS;
  const seen = new Set();
  const found = [];
  for (const port of ports) {
    const targets = await httpGetJsonAsync(`http://127.0.0.1:${port}/json/list`);
    if (!Array.isArray(targets)) continue;
    for (const t of targets) {
      if (
        t.type === 'page' &&
        t.id &&
        t.webSocketDebuggerUrl &&
        !String(t.url || '').startsWith('data:') &&
        !String(t.url || '').startsWith('devtools://') &&
        !String(t.url || '').startsWith('chrome-extension://') &&
        !seen.has(t.id)
      ) {
        seen.add(t.id);
        found.push(t);
      }
    }
  }
  return found;
}

function evalOnWsAsync(ws, expression, id) {
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      ws.removeEventListener('message', onMsg);
      resolve(null);
    }, 1500);
    const onMsg = (evt) => {
      try {
        const parsed = JSON.parse(String(evt.data || ''));
        if (parsed.id === id) {
          clearTimeout(timer);
          ws.removeEventListener('message', onMsg);
          resolve(parsed.result?.result?.value || null);
        }
      } catch {
        // ignore
      }
    };
    ws.addEventListener('message', onMsg);
    ws.send(JSON.stringify({ id, method: 'Runtime.evaluate', params: { expression, returnByValue: true } }));
  });
}

async function main() {
  const args = new Set(process.argv.slice(2));
  if (args.has('--setup-cdp')) {
    await setupCdpShortcuts();
    return;
  }

  try {
    fs.mkdirSync(STATE_DIR, { recursive: true, mode: 0o700 });
    if (process.platform !== 'win32') {
      try { fs.chmodSync(STATE_DIR, 0o700); } catch { /* ignore */ }
    }
    if (fs.existsSync(PID_FILE)) {
      const pidSt = fs.lstatSync(PID_FILE);
      if (pidSt.isSymbolicLink()) {
        fs.unlinkSync(PID_FILE);
      } else {
        const oldPid = Number(fs.readFileSync(PID_FILE, 'utf8').trim());
        if (Number.isInteger(oldPid) && oldPid > 0 && oldPid !== process.pid) {
          try {
            process.kill(oldPid, 0);
            return; // already running
          } catch {
            // stale pid
          }
        }
      }
    }
    fs.writeFileSync(PID_FILE, String(process.pid), { encoding: 'utf8', mode: 0o600 });
  } catch {
    // ignore
  }

  const attachedTargets = new Map(); // Map<targetId, { ws, title, lastInjectedKey }>
  const rejectedTargets = new Map(); // Map<targetId, { attempts, nextRetryAt }>
  let msgId = 1;
  let inFlight = false;

  const openWsAsync = (wsUrl) =>
    new Promise((resolve) => {
      const sock = new WebSocket(wsUrl);
      const t = setTimeout(() => {
        try { sock.close(); } catch { /* ignore */ }
        resolve(null);
      }, 1500);
      sock.addEventListener('open', () => { clearTimeout(t); resolve(sock); }, { once: true });
      sock.addEventListener('error', () => { clearTimeout(t); resolve(null); }, { once: true });
      sock.addEventListener('close', () => { clearTimeout(t); resolve(null); }, { once: true });
    });

  const tick = async () => {
    if (inFlight) return;
    inFlight = true;
    try {
      const candidates = await listCandidateTargetsAsync();
      const candidateIds = new Set(candidates.map((c) => c.id));
      const targetById = new Map(candidates.map((c) => [c.id, c]));

      for (const [tid, entry] of attachedTargets.entries()) {
        if (!candidateIds.has(tid) || !entry.ws || entry.ws.readyState !== WebSocket.OPEN) {
          try { entry.ws?.close(); } catch { /* ignore */ }
          attachedTargets.delete(tid);
        }
      }

      for (const target of candidates) {
        if (attachedTargets.has(target.id)) continue;
        const rej = rejectedTargets.get(target.id);
        if (rej && Date.now() < rej.nextRetryAt) continue;
        const sock = await openWsAsync(target.webSocketDebuggerUrl);
        if (!sock || sock.readyState !== WebSocket.OPEN) continue;

        const initialTitle = target.title || '';
        const initialUrl = target.url || '';
        const snap = await loadActiveSnapshotAsync(initialTitle, extractConvIdFromUrl(initialUrl));
        const res = await evalOnWsAsync(sock, buildInjectScript(snap), msgId++);
        if (res?.mounted) {
          rejectedTargets.delete(target.id);
          sock.addEventListener('close', () => attachedTargets.delete(target.id), { once: true });
          sock.addEventListener('error', () => attachedTargets.delete(target.id), { once: true });
          attachedTargets.set(target.id, {
            ws: sock,
            title: res.title || initialTitle,
            url: res.href || initialUrl,
            lastInjectedKey: `${snap.conversationId || ''}:${snap.mtimeMs || 0}:${snap.cacheWarmth || ''}:${snap.found ? 1 : 0}`,
          });
        } else {
          try { sock.close(); } catch { /* ignore */ }
          const prevAttempts = rej ? rej.attempts : 0;
          rejectedTargets.set(target.id, {
            attempts: prevAttempts + 1,
            nextRetryAt: Date.now() + 15000,
          });
        }
      }

      for (const [tid, entry] of attachedTargets.entries()) {
        if (!entry.ws || entry.ws.readyState !== WebSocket.OPEN) continue;
        const liveTarget = targetById.get(tid);
        if (liveTarget) {
          if (liveTarget.title) entry.title = liveTarget.title;
          if (liveTarget.url) entry.url = liveTarget.url;
        }
        const snap = await loadActiveSnapshotAsync(entry.title, extractConvIdFromUrl(entry.url));
        const injectKey = `${snap.conversationId || ''}:${snap.mtimeMs || 0}:${snap.cacheWarmth || ''}:${snap.found ? 1 : 0}`;
        if (entry.lastInjectedKey === injectKey) continue;
        const res = await evalOnWsAsync(entry.ws, buildInjectScript(snap), msgId++);
        if (res?.title) entry.title = res.title;
        if (res?.href) entry.url = res.href;
        entry.lastInjectedKey = injectKey;
      }
    } finally {
      inFlight = false;
    }
  };

  await tick();
  if (args.has('--once')) {
    for (const entry of attachedTargets.values()) {
      try { entry.ws.close(); } catch { /* ignore */ }
    }
    return;
  }
  setInterval(() => {
    void tick();
  }, 2000);
}

void main();
