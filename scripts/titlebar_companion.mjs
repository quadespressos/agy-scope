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
const HEAD_BYTES = 8192;
const HEAD_SIG_BYTES = 512;
const READ_CHUNK_BYTES = 4 * 1024 * 1024;
const MAX_CARRY_BYTES = 64 * 1024 * 1024;
const MAX_ACCUM_FILES = 32;
const LISTING_TTL_MS = 6000;
const WARN_TOKENS = 120_000;
const URGENT_TOKENS = 160_000;
const GAP_RISK_SECONDS = 40;
const CACHE_TTL_CLIFF_SECONDS = 300;
const VALID_CONV_ID_RE = /^[a-zA-Z0-9_-]+$/;

const PRICING_TIERS = [
  { needles: ['3.5-flash-lite', '3.5_flash_lite'], inputPer1M: 0.3, cachedPer1M: 0.03, outputPer1M: 2.5 },
  { needles: ['flash-lite', 'flash_lite'], inputPer1M: 0.1, cachedPer1M: 0.025, outputPer1M: 0.4 },
  { needles: ['3.8-flash', 'gemini-3.8-flash', '3.6-flash', 'gemini-3.6-flash'], inputPer1M: 0.75, cachedPer1M: 0.075, outputPer1M: 3.75 },
  { needles: ['omni-1.2-flash', 'gemini-omni-1.2-flash', 'omni-flash'], inputPer1M: 1.5, cachedPer1M: 0.15, outputPer1M: 9.0 },
  { needles: ['flash'], inputPer1M: 0.3, cachedPer1M: 0.075, outputPer1M: 2.5 },
  { needles: ['4-live-translate', 'gemini-4-live-translate'], inputPer1M: 3.5, cachedPer1M: 0.35, outputPer1M: 21.0 },
  { needles: ['4-live', 'gemini-4-live'], inputPer1M: 0.75, cachedPer1M: 0.075, outputPer1M: 4.5 },
  { needles: ['transcribe-live-1', 'gemini-transcribe-live-1'], inputPer1M: 2.5, cachedPer1M: 0.25, outputPer1M: 15.0 },
  { needles: ['transcribe-1', 'gemini-transcribe-1'], inputPer1M: 1.25, cachedPer1M: 0.125, outputPer1M: 7.5 },
  { needles: ['nano-banana-3', 'gemini-nano-banana-3'], inputPer1M: 1.5, cachedPer1M: 0.15, outputPer1M: 7.5 },
  { needles: ['genie-4'], inputPer1M: 1.5, cachedPer1M: 0.15, outputPer1M: 9.0 },
  { needles: ['carbon', 'argon'], inputPer1M: 4.0, cachedPer1M: 0.2, outputPer1M: 20.0 },
  { needles: ['neon'], inputPer1M: 3.0, cachedPer1M: 0.15, outputPer1M: 15.0 },
  { needles: ['hydrogen'], inputPer1M: 1.5, cachedPer1M: 0.075, outputPer1M: 7.5 },
  {
    needles: ['pro', 'gemini-4', 'gemini-3', 'gemini-2.5'],
    inputPer1M: 1.25,
    cachedPer1M: 0.3125,
    outputPer1M: 10.0,
  },
  { needles: ['opus'], inputPer1M: 5.0, cachedPer1M: 0.5, outputPer1M: 25.0 },
  { needles: ['haiku'], inputPer1M: 1.0, cachedPer1M: 0.1, outputPer1M: 5.0 },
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

async function readHeadAsync(filePath) {
  const fh = await fsp.open(filePath, 'r');
  try {
    const st = await fh.stat();
    const headLen = Math.min(st.size, HEAD_BYTES);
    if (headLen <= 0) return { head: '', size: st.size, mtimeMs: st.mtimeMs };
    const headBuf = Buffer.alloc(headLen);
    const { bytesRead } = await fh.read(headBuf, 0, headLen, 0);
    return { head: headBuf.toString('utf8', 0, bytesRead), size: st.size, mtimeMs: st.mtimeMs };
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

// Head-derived titles only change while the file is smaller than HEAD_BYTES, so cache by fp
// (and mtime/size until the head is complete) instead of re-reading every 2s tick.
const headTitleCache = new Map(); // fp -> { title, size, mtimeMs }

async function getHeadTitleAsync(item) {
  const cached = headTitleCache.get(item.fp);
  if (cached && (cached.size >= HEAD_BYTES || (cached.size === item.size && cached.mtimeMs === item.mtimeMs))) {
    return cached.title;
  }
  const data = await readHeadAsync(item.fp);
  const title = extractTitleFromHead(data.head);
  if (headTitleCache.size > 256) headTitleCache.clear();
  headTitleCache.set(item.fp, { title, size: data.size, mtimeMs: data.mtimeMs });
  return title;
}

const annotationCache = new Map(); // convId -> { title, annMtimeMs }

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
    const cached = annotationCache.get(convId);
    if (cached && cached.annMtimeMs === st.mtimeMs) return cached;
    const [realAnnDir, realAnnPath] = await Promise.all([fsp.realpath(annDir), fsp.realpath(annPath)]);
    if (!realAnnPath.startsWith(`${realAnnDir}${path.sep}`)) {
      return { title: '', annMtimeMs: 0 };
    }
    const raw = await fsp.readFile(realAnnPath, 'utf8');
    const match = PB_TITLE_RE.exec(raw);
    const title = match && match[1] ? match[1].replace(/\\"/g, '"').trim() : '';
    const res = { title, annMtimeMs: st.mtimeMs };
    if (annotationCache.size > 256) annotationCache.clear();
    annotationCache.set(convId, res);
    return res;
  } catch {
    return { title: '', annMtimeMs: 0 };
  }
}

// Whole-session accumulators, advanced incrementally: we remember the byte offset per transcript
// and only parse bytes appended since the last tick. Truncation/replacement resets the file.
const sessionAccum = new Map(); // fp -> accumulator

function newAccum(ino, headSig) {
  return {
    ino,
    headSig,
    offset: 0,
    carry: Buffer.alloc(0),
    plannerCount: 0,
    sessionCostUsd: 0,
    sessionCacheSavingsUsd: 0,
    prevTs: null,
    latestGapSec: null,
    latestTps: null,
    zeroCacheStreak: 0,
    latest: null,
    mtimeMs: 0,
    size: 0,
  };
}

function applyPlannerNode(acc, pn) {
  const model = String(pn.model || 'Unknown');
  const inp = Math.max(0, Number(pn.input_tokens || 0));
  const cached = Math.max(0, Number(pn.cache_read_tokens || 0));
  const out = Math.max(0, Number(pn.output_tokens || 0));
  const r = resolveRates(model);
  acc.plannerCount++;
  acc.sessionCostUsd += (inp * r.inputPer1M + cached * r.cachedPer1M + out * r.outputPer1M) / 1_000_000;
  acc.sessionCacheSavingsUsd += (cached * Math.max(0, r.inputPer1M - r.cachedPer1M)) / 1_000_000;

  if (cached === 0 && inp + cached >= cacheMinFloorForModel(model)) acc.zeroCacheStreak++;
  else if (cached > 0) acc.zeroCacheStreak = 0;

  const curCreated = pn.created_at || pn.createdAt;
  const curTs = curCreated ? Date.parse(curCreated) : NaN;
  if (Number.isFinite(curTs) && acc.prevTs !== null && curTs >= acc.prevTs) {
    acc.latestGapSec = Math.round(((curTs - acc.prevTs) / 1000) * 10) / 10;
  }
  if (Number.isFinite(curTs)) acc.prevTs = curTs;

  let durMs = Number(pn.duration_ms || 0);
  if (!(durMs > 0) && Number.isFinite(curTs)) {
    const endCreated = pn.completed_at || pn.completedAt || pn.updated_at || pn.updatedAt;
    const endTs = endCreated ? Date.parse(endCreated) : NaN;
    if (Number.isFinite(endTs) && endTs > curTs) {
      durMs = endTs - curTs;
    }
  }
  if (durMs > 0 && out > 0) {
    acc.latestTps = Math.round((out / (durMs / 1000)) * 10) / 10;
  }
  acc.latest = { model, inp, cached, createdAt: pn.created_at || pn.createdAt || '' };
}

function consumeLine(acc, line) {
  const s = line.trim();
  // Cheap pre-filter: only PLANNER_RESPONSE lines contribute to cost/context.
  if (!s || !s.includes('PLANNER_RESPONSE')) return;
  try {
    const obj = JSON.parse(s);
    if (obj && obj.type === 'PLANNER_RESPONSE') applyPlannerNode(acc, obj);
  } catch {
    // ignore malformed line
  }
}

async function updateSessionAccumAsync(fp) {
  const fh = await fsp.open(fp, 'r');
  try {
    const st = await fh.stat();
    const sigLen = Math.min(HEAD_SIG_BYTES, st.size);
    const sigBuf = Buffer.alloc(sigLen);
    if (sigLen > 0) await fh.read(sigBuf, 0, sigLen, 0);
    let acc = sessionAccum.get(fp);
    const cmpLen = acc ? Math.min(acc.headSig.length, sigBuf.length) : 0;
    const replaced = acc && (
      st.size < acc.offset
      || (acc.ino && st.ino && acc.ino !== st.ino)
      || (cmpLen > 0 && !sigBuf.subarray(0, cmpLen).equals(acc.headSig.subarray(0, cmpLen)))
    );
    if (!acc || replaced) {
      acc = newAccum(st.ino, sigBuf);
      sessionAccum.delete(fp);
      if (sessionAccum.size >= MAX_ACCUM_FILES) {
        const oldest = sessionAccum.keys().next().value;
        if (oldest !== undefined) sessionAccum.delete(oldest);
      }
      sessionAccum.set(fp, acc);
    }
    if (acc.headSig.length < sigBuf.length) acc.headSig = sigBuf;

    while (acc.offset < st.size) {
      const len = Math.min(READ_CHUNK_BYTES, st.size - acc.offset);
      const buf = Buffer.alloc(len);
      const { bytesRead } = await fh.read(buf, 0, len, acc.offset);
      if (bytesRead <= 0) break;
      acc.offset += bytesRead;
      const data = acc.carry.length ? Buffer.concat([acc.carry, buf.subarray(0, bytesRead)]) : buf.subarray(0, bytesRead);
      let start = 0;
      let nl = data.indexOf(10, start);
      while (nl !== -1) {
        consumeLine(acc, data.toString('utf8', start, nl));
        start = nl + 1;
        nl = data.indexOf(10, start);
      }
      // Keep an unterminated trailing line (copied, so the chunk buffer can be freed) for the next read.
      acc.carry = start < data.length ? Buffer.from(data.subarray(start)) : Buffer.alloc(0);
      if (acc.carry.length > MAX_CARRY_BYTES) acc.carry = Buffer.alloc(0);
    }
    acc.mtimeMs = st.mtimeMs;
    acc.size = st.size;
    return acc;
  } finally {
    await fh.close();
  }
}

function cacheWarmthFor(latestTsMs) {
  if (!Number.isFinite(latestTsMs)) return 'Warm';
  const elapsedSec = Math.max(0, Math.floor((Date.now() - latestTsMs) / 1000));
  if (elapsedSec >= 1140) return 'Expired';
  if (elapsedSec >= CACHE_TTL_CLIFF_SECONDS) return 'Cold';
  if (elapsedSec >= GAP_RISK_SECONDS) return 'Cooling';
  return 'Warm';
}

const parsedSnapshotCache = new Map();
let transcriptListing = { brainDir: '', at: 0, realBrainDir: '', items: [] };
const lastMatchByTarget = new Map();

async function listTranscriptsAsync(brainDir, force) {
  if (
    !force
    && transcriptListing.brainDir === brainDir
    && Date.now() - transcriptListing.at < LISTING_TTL_MS
  ) {
    return transcriptListing;
  }
  const brainSt = await fsp.lstat(brainDir);
  if (brainSt.isSymbolicLink() || !brainSt.isDirectory()) {
    throw new Error('brain dir unavailable');
  }
  const realBrainDir = await fsp.realpath(brainDir);
  const entries = await fsp.readdir(realBrainDir);
  const items = [];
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
        items.push({ convId, fp: realFp, mtimeMs: fSt.mtimeMs, size: fSt.size });
      } catch {
        // skip
      }
    })
  );
  items.sort((a, b) => b.mtimeMs - a.mtimeMs);
  transcriptListing = { brainDir, at: Date.now(), realBrainDir, items };
  return transcriptListing;
}

async function loadActiveSnapshotAsync(windowTitle, preferredConvId = '') {
  const brainDir = resolveBrainDir();
  const targetPrefix = `${windowTitle || ''}\u0000${preferredConvId || ''}`;
  const prevMatch = lastMatchByTarget.get(targetPrefix);
  const titleChanged = !prevMatch;
  let listing;
  try {
    listing = await listTranscriptsAsync(brainDir, titleChanged);
    if (preferredConvId && !listing.items.some((t) => t.convId === preferredConvId)) {
      // A brand-new conversation may not be in a cached listing yet.
      listing = await listTranscriptsAsync(brainDir, true);
    }
  } catch {
    return { found: false, title: 'No active transcript', mtimeMs: 0, alerts: [] };
  }
  const transcripts = listing.items;

  if (transcripts.length === 0) {
    return { found: false, title: 'No active transcript', mtimeMs: 0, alerts: [] };
  }

  const hints = extractTitleHints(windowTitle);
  const fullWindowLow = String(windowTitle || '').toLowerCase();

  let chosen = null;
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
    // Match recent transcripts against the window title. The decision is memoised per window
    // title + candidate set, so an unmatched title costs no file reads on later ticks.
    const top = transcripts.slice(0, 12);
    const matchKey = `${targetPrefix}\u0000${top.map((t) => `${t.convId}:${t.size}`).join(',')}`;
    if (prevMatch && prevMatch.key === matchKey) {
      chosen = transcripts.find((t) => t.convId === prevMatch.convId) || transcripts[0];
      if (chosen.convId === prevMatch.convId) {
        chosenAnn = { title: prevMatch.annTitle, annMtimeMs: prevMatch.annMtimeMs };
      }
    } else {
      chosen = transcripts[0];
      for (const item of top) {
        try {
          const ann = await readAnnotationTitleAsync(brainDir, item.convId);
          if (ann.title && titleMatchesWindow(ann.title.toLowerCase(), fullWindowLow, hints)) {
            chosen = item;
            chosenAnn = ann;
            break;
          }
          const t = (await getHeadTitleAsync(item)).toLowerCase();
          if (titleMatchesWindow(t, fullWindowLow, hints)) {
            chosen = item;
            chosenAnn = ann;
            break;
          }
        } catch {
          // skip (e.g. transcript deleted mid-scan)
        }
      }
      if (lastMatchByTarget.size > 64) lastMatchByTarget.clear();
      lastMatchByTarget.set(targetPrefix, {
        key: matchKey,
        convId: chosen.convId,
        annTitle: chosenAnn.title,
        annMtimeMs: chosenAnn.annMtimeMs,
      });
    }
  } else {
    if (lastMatchByTarget.size > 64) lastMatchByTarget.clear();
    lastMatchByTarget.set(targetPrefix, {
      key: `${targetPrefix}\u0000`,
      convId: chosen.convId,
      annTitle: '',
      annMtimeMs: 0,
    });
  }

  if (!chosenAnn.title && !chosenAnn.annMtimeMs) {
    chosenAnn = await readAnnotationTitleAsync(brainDir, chosen.convId);
  }

  let acc;
  let headTitle;
  try {
    acc = await updateSessionAccumAsync(chosen.fp);
    headTitle = chosenAnn.title ? '' : await getHeadTitleAsync({ ...chosen, size: acc.size, mtimeMs: acc.mtimeMs });
  } catch {
    // Transcript deleted/unreadable between listing and read: drop cached state and report empty.
    sessionAccum.delete(chosen.fp);
    headTitleCache.delete(chosen.fp);
    transcriptListing.at = 0;
    return { found: false, conversationId: chosen.convId, title: chosenAnn.title || 'No active transcript', mtimeMs: 0, alerts: [] };
  }
  const title = chosenAnn.title || headTitle;

  const cacheKey = `${chosen.fp}:${acc.mtimeMs}:${acc.size}:${chosenAnn.annMtimeMs}`;
  const cachedSnap = parsedSnapshotCache.get(cacheKey);
  if (cachedSnap) {
    // Warmth is time-based, so refresh it even when the transcript is unchanged.
    return cachedSnap.found ? { ...cachedSnap, cacheWarmth: cacheWarmthFor(cachedSnap.latestTsMs) } : cachedSnap;
  }

  if (acc.plannerCount === 0 || !acc.latest) {
    const emptySnap = { found: false, conversationId: chosen.convId, title, mtimeMs: acc.mtimeMs, alerts: [] };
    if (parsedSnapshotCache.size > 24) parsedSnapshotCache.clear();
    parsedSnapshotCache.set(cacheKey, emptySnap);
    return emptySnap;
  }

  const { model, inp, cached } = acc.latest;
  const totalContextTokens = inp + cached;
  const compactionCeiling = compactionCeilingForModel(model);
  const warnTokens = compactionCeiling === 200_000 ? WARN_TOKENS : Math.round(compactionCeiling * 0.6);
  const urgentTokens = compactionCeiling === 200_000 ? URGENT_TOKENS : Math.round(compactionCeiling * 0.8);
  const contextPct = Math.min(100, Math.round((totalContextTokens / Math.max(1, compactionCeiling)) * 100));
  const cacheHitPct = totalContextTokens > 0 ? Math.round((cached / totalContextTokens) * 1000) / 10 : 0;
  const latestTsMs = acc.latest.createdAt ? Date.parse(acc.latest.createdAt) : NaN;
  const cacheWarmth = cacheWarmthFor(latestTsMs);
  const latestGapSec = acc.latestGapSec;
  const zeroCacheStreak = acc.zeroCacheStreak;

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
    mtimeMs: acc.mtimeMs,
    title,
    model,
    totalContextTokens,
    compactionCeiling,
    contextPct,
    cacheHitPct,
    cacheWarmth,
    latestTsMs,
    sessionCostUsd: acc.sessionCostUsd,
    sessionCacheSavingsUsd: acc.sessionCacheSavingsUsd,
    latestTps: acc.latestTps,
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

// Detects Antigravity's light/dark theme in-page (workbench body classes, then the actual
// background luminance, then the OS preference). Shared by the full inject and the cheap probe.
const THEME_DETECT_JS = `const agyIsLight = () => {
      const cls = ((document.body && document.body.className) || '') + ' ' + (document.documentElement.className || '');
      if (/\\b(vscode-light|theme-light|light-theme|hc-light)\\b/.test(cls)) return true;
      if (/\\b(vscode-dark|theme-dark|dark-theme|hc-black|vscode-high-contrast)\\b/.test(cls)) return false;
      const cs = document.body ? getComputedStyle(document.body).backgroundColor : '';
      const m = /rgba?\\(\\s*(\\d+)[,\\s]+(\\d+)[,\\s]+(\\d+)(?:[,\\s/]+([\\d.]+))?/.exec(cs || '');
      if (m && (m[4] === undefined || Number(m[4]) > 0.5)) {
        return (0.2126 * Number(m[1]) + 0.7152 * Number(m[2]) + 0.0722 * Number(m[3])) > 150;
      }
      return Boolean(window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches);
    };`;

// Cheap per-tick probe: is the pill still mounted? (Antigravity re-renders can drop it.)
// Also keeps the light/dark class in sync without rebuilding the popover.
const PROBE_SCRIPT = `(() => {
    ${THEME_DETECT_JS}
    const pill = document.getElementById('agy-scope-titlebar-pill');
    if (!pill || !pill.isConnected) return { present: false };
    const light = agyIsLight();
    pill.classList.toggle('agy-light', light);
    const pop = document.getElementById('agy-scope-titlebar-popover');
    if (pop) pop.classList.toggle('agy-light', light);
    return { present: true, title: document.title, href: window.location.href };
  })()`;

function buildInjectScript(snap) {
  return `(() => {
    const snap = ${JSON.stringify(snap)};
    const STYLE_ID = 'agy-scope-titlebar-style';
    const PILL_ID = 'agy-scope-titlebar-pill';
    const POP_ID = 'agy-scope-titlebar-popover';
    ${THEME_DETECT_JS}

    if (!document.getElementById(STYLE_ID)) {
      const style = document.createElement('style');
      style.id = STYLE_ID;
      style.textContent = \`
        #\${PILL_ID}, #\${POP_ID} {
          --agy-bg: rgba(24,27,34,0.92); --agy-bg-hover: rgba(36,41,52,0.98); --agy-pop-bg: rgba(18,21,28,0.97);
          --agy-fg: #e5e7eb; --agy-fg-strong: #f3f4f6; --agy-muted: #9ca3af;
          --agy-border: rgba(255,255,255,0.14); --agy-border-hover: rgba(255,255,255,0.28);
          --agy-card: rgba(255,255,255,0.04); --agy-card-border: rgba(255,255,255,0.07); --agy-track: rgba(255,255,255,0.09);
          --agy-alert-bg: rgba(245,158,11,0.14); --agy-alert-fg: #fde68a; --agy-shadow: 0 12px 34px rgba(0,0,0,0.55);
        }
        #\${PILL_ID}.agy-light, #\${POP_ID}.agy-light {
          --agy-bg: rgba(255,255,255,0.94); --agy-bg-hover: #f1f3f6; --agy-pop-bg: rgba(255,255,255,0.98);
          --agy-fg: #1f2328; --agy-fg-strong: #0f1115; --agy-muted: #57606a;
          --agy-border: rgba(0,0,0,0.14); --agy-border-hover: rgba(0,0,0,0.28);
          --agy-card: rgba(0,0,0,0.03); --agy-card-border: rgba(0,0,0,0.08); --agy-track: rgba(0,0,0,0.08);
          --agy-alert-bg: rgba(245,158,11,0.16); --agy-alert-fg: #7a4b00; --agy-shadow: 0 12px 34px rgba(0,0,0,0.18);
        }
        #\${PILL_ID} {
          display: inline-flex; align-items: center; gap: 6px;
          max-width: 260px; overflow: hidden;
          height: 24px; margin: 0 6px; padding: 0 10px;
          border-radius: 999px; border: 1px solid var(--agy-border);
          background: var(--agy-bg); color: var(--agy-fg);
          font-family: 'Segoe UI', -apple-system, sans-serif;
          font-size: 11.5px; font-weight: 500; line-height: 1;
          white-space: nowrap; cursor: pointer;
          -webkit-app-region: no-drag; user-select: none;
        }
        #\${PILL_ID}:hover { background: var(--agy-bg-hover); border-color: var(--agy-border-hover); }
        #\${PILL_ID}:focus-visible { outline: 2px solid #3b82f6; outline-offset: 2px; }
        #\${PILL_ID} .agy-scope-dot { width: 7px; height: 7px; border-radius: 50%; background: #22c55e; flex-shrink: 0; }
        #\${PILL_ID} .agy-scope-txt { overflow: hidden; text-overflow: ellipsis; }
        #\${PILL_ID}.warn .agy-scope-dot { background: #f59e0b; }
        #\${PILL_ID}.urgent .agy-scope-dot { background: #ef4444; }
        #\${POP_ID} {
          position: fixed; top: 38px; right: 140px; width: 340px;
          max-width: calc(100vw - 24px); max-height: calc(100vh - 56px); overflow-y: auto;
          z-index: 999999;
          padding: 12px; border-radius: 12px; border: 1px solid var(--agy-border);
          background: var(--agy-pop-bg); backdrop-filter: blur(16px); color: var(--agy-fg);
          box-shadow: var(--agy-shadow); font-family: 'Segoe UI', sans-serif;
          font-size: 12px; -webkit-app-region: no-drag;
        }
        #\${POP_ID}.hidden { display: none; }
        #\${POP_ID} .cg-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; margin-top: 10px; }
        #\${POP_ID} .cg-card { background: var(--agy-card); border: 1px solid var(--agy-card-border); border-radius: 8px; padding: 6px 8px; }
        #\${POP_ID} .cg-label { font-size: 10px; color: var(--agy-muted); display: block; }
        #\${POP_ID} .cg-val { font-size: 12px; font-weight: 600; color: var(--agy-fg-strong); }
        #\${POP_ID} .cg-muted { font-size: 11px; color: var(--agy-muted); }
        #\${POP_ID} .cg-bar { height: 6px; border-radius: 999px; background: var(--agy-track); overflow: hidden; margin-top: 6px; }
        #\${POP_ID} .cg-fill { height: 100%; background: #22c55e; }
        #\${POP_ID} .cg-fill.warn { background: #f59e0b; }
        #\${POP_ID} .cg-fill.urgent { background: #ef4444; }
        #\${POP_ID} .cg-alert { font-size: 11px; padding: 5px 8px; border-radius: 6px; background: var(--agy-alert-bg); color: var(--agy-alert-fg); margin-top: 6px; }
      \`;
      document.head.appendChild(style);
    }

    const setPopOpen = (open, focusPill) => {
      const p = document.getElementById(PILL_ID);
      const pp = document.getElementById(POP_ID);
      if (!pp) return;
      pp.classList.toggle('hidden', !open);
      if (open && p) {
        const r = p.getBoundingClientRect();
        pp.style.top = Math.round(r.bottom + 6) + 'px';
        const right = Math.max(12, Math.round(window.innerWidth - r.right));
        const popW = pp.offsetWidth || 340;
        pp.style.right = Math.min(right, Math.max(12, window.innerWidth - popW - 12)) + 'px';
      }
      if (p) {
        p.setAttribute('aria-expanded', open ? 'true' : 'false');
        if (!open && focusPill) p.focus();
      }
    };

    // Document-level listeners are bound once per page (not per remount) and look the
    // elements up by id at event time, so remounts never stack listeners.
    if (!window.__agyScopeTitlebarBound) {
      window.__agyScopeTitlebarBound = true;
      document.addEventListener('click', (e) => {
        const p = document.getElementById(PILL_ID);
        const pp = document.getElementById(POP_ID);
        if (!pp || pp.classList.contains('hidden')) return;
        if (!pp.contains(e.target) && !(p && p.contains(e.target))) setPopOpen(false, false);
      });
      document.addEventListener('keydown', (e) => {
        if (e.key !== 'Escape') return;
        const pp = document.getElementById(POP_ID);
        if (!pp || pp.classList.contains('hidden')) return;
        e.stopPropagation();
        setPopOpen(false, true);
      }, true);
      window.addEventListener('resize', () => {
        const pp = document.getElementById(POP_ID);
        if (pp && !pp.classList.contains('hidden')) setPopOpen(true, false);
      });
    }

    const anchor = Array.from(document.querySelectorAll('button, [role="button"]'))
      .find((b) => (b.textContent || '').includes('Open IDE'));
    let pill = document.getElementById(PILL_ID);
    if (!pill) {
      if (!anchor || !anchor.parentElement) return { mounted: false, title: document.title };
      pill = document.createElement('button');
      pill.id = PILL_ID;
      pill.type = 'button';
      pill.title = 'AGY Scope — click for session telemetry';
      pill.setAttribute('aria-haspopup', 'dialog');
      pill.setAttribute('aria-controls', POP_ID);
      pill.setAttribute('aria-expanded', 'false');
      const dotSpan = document.createElement('span');
      dotSpan.className = 'agy-scope-dot';
      dotSpan.setAttribute('aria-hidden', 'true');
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
        pop.setAttribute('role', 'dialog');
        pop.setAttribute('aria-label', 'AGY Scope session telemetry');
        document.body.appendChild(pop);
      }
      pill.addEventListener('click', (e) => {
        e.stopPropagation();
        const pp = document.getElementById(POP_ID);
        setPopOpen(Boolean(pp && pp.classList.contains('hidden')), false);
      });
    }

    const isLight = agyIsLight();
    pill.classList.toggle('agy-light', isLight);
    const popEl = document.getElementById(POP_ID);
    if (popEl) popEl.classList.toggle('agy-light', isLight);
    pill.classList.remove('healthy', 'warn', 'urgent');
    pill.classList.add(snap.status || 'healthy');
    const fmtK = (raw) => {
      const n = Number(raw) || 0;
      if (n >= 1e6) return Math.round(n / 1e5) / 10 + 'M';
      return n >= 1000 ? Math.round(n / 1000) + 'K' : String(Math.max(0, Math.round(n)));
    };
    const txt = pill.querySelector('.agy-scope-txt');
    if (txt) {
      txt.textContent = snap.found
        ? fmtK(snap.totalContextTokens) + '/' + fmtK(snap.compactionCeiling) + ' (' + (Number(snap.contextPct) || 0) + '%) · ' + Math.round(Number(snap.cacheHitPct) || 0) + '% ' + (snap.cacheWarmth || 'Warm') + ' · $' + Number(snap.sessionCostUsd || 0).toFixed(2)
        : 'AGY · No transcript';
    }
    const pop = document.getElementById(POP_ID);
    if (pop && snap.found) {
      const pct = Math.min(100, Math.max(0, Number(snap.contextPct || 0)));
      const cls = snap.status === 'urgent' ? 'urgent' : snap.status === 'warn' ? 'warn' : '';
      const frag = document.createDocumentFragment();

      const titleEl = document.createElement('div');
      titleEl.style.cssText = 'font-weight:600;font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap';
      titleEl.textContent = String(snap.title || '');
      frag.appendChild(titleEl);

      const modelEl = document.createElement('div');
      modelEl.className = 'cg-muted';
      modelEl.style.marginTop = '2px';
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
        ['Gap / Speed', (snap.gapSeconds != null ? snap.gapSeconds + 's' : '—') + ' · ' + (snap.latestTps != null ? snap.latestTps + ' t/s' : '— t/s')],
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
      emptyEl.className = 'cg-muted';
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
    let settled = false;
    const cleanup = () => {
      clearTimeout(timer);
      ws.removeEventListener('message', onMsg);
      ws.removeEventListener('close', onDone);
      ws.removeEventListener('error', onDone);
    };
    const settle = (val) => {
      if (settled) return;
      settled = true;
      cleanup();
      resolve(val);
    };
    const timer = setTimeout(() => settle(null), 1500);
    const onDone = () => settle(null);
    const onMsg = (evt) => {
      try {
        const parsed = JSON.parse(String(evt.data || ''));
        if (parsed.id === id) {
          settle(parsed.result?.result?.value || null);
        }
      } catch {
        // ignore
      }
    };
    ws.addEventListener('message', onMsg);
    ws.addEventListener('close', onDone, { once: true });
    ws.addEventListener('error', onDone, { once: true });
    try {
      ws.send(JSON.stringify({ id, method: 'Runtime.evaluate', params: { expression, returnByValue: true } }));
    } catch {
      settle(null);
    }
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
          } catch (err) {
            if (err && err.code === 'EPERM') {
              return; // live process owned by another/elevated user
            }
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
  let lastTickError = '';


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
      for (const tid of rejectedTargets.keys()) {
        if (!candidateIds.has(tid)) {
          rejectedTargets.delete(tid);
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
        if (entry.lastInjectedKey === injectKey) {
          // Unchanged data: cheap existence probe so a pill dropped by a re-render is re-mounted.
          const probe = await evalOnWsAsync(entry.ws, PROBE_SCRIPT, msgId++);
          if (probe?.present) {
            if (probe.title) entry.title = probe.title;
            if (probe.href) entry.url = probe.href;
            continue;
          }
          if (probe === null) continue; // eval timed out; retry next tick rather than re-injecting blindly
        }
        const res = await evalOnWsAsync(entry.ws, buildInjectScript(snap), msgId++);
        if (res?.title) entry.title = res.title;
        if (res?.href) entry.url = res.href;
        // Only remember the key once the pill is actually mounted, so a failed mount retries.
        entry.lastInjectedKey = res?.mounted ? injectKey : '';
      }
    } catch (err) {
      // Never let a tick reject: setInterval(() => void tick()) would surface it as an
      // unhandledRejection and kill the companion (e.g. a transcript deleted mid-read).
      const msg = String(err?.message || err);
      if (msg !== lastTickError) {
        lastTickError = msg;
        console.error(`[agy-scope titlebar] tick failed: ${msg}`);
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
  const interval = setInterval(() => {
    void tick();
  }, 2000);
  const shutdown = () => {
    clearInterval(interval);
    for (const entry of attachedTargets.values()) {
      try { entry.ws.close(); } catch { /* ignore */ }
    }
    try {
      if (fs.existsSync(PID_FILE) && fs.readFileSync(PID_FILE, 'utf8').trim() === String(process.pid)) {
        fs.unlinkSync(PID_FILE);
      }
    } catch { /* ignore */ }
    process.exit(0);
  };
  process.once('SIGINT', shutdown);
  process.once('SIGTERM', shutdown);
}

void main();
