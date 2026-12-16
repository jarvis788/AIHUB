#!/usr/bin/env node
/**
 * AIHUB — Cross-Platform Host Daemon (Windows / macOS / Linux, Zero Dependencies)
 *
 * Reads real active task titles, project workspaces, and real Token usage (read-only) from:
 *   - Antigravity: ~/.gemini/antigravity/conversation_summaries.db
 *                  + brain/<conversation_id>/.system_generated/logs/transcript.jsonl
 *   - Codex:       ~/.codex/state_5.sqlite (threads.tokens_used + tail of rollout_path)
 * Plus detects running UnrealEditor projects (for global mutex locks) and Git repos.
 */

import { execFile, spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { canOpenChat, handleChatRequest } from "./new-chat.mjs";

const execFileAsync = promisify(execFile);
const __dirname = path.dirname(fileURLToPath(import.meta.url));

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith("--")) {
      const k = a.slice(2);
      const v = argv[i + 1] && !argv[i + 1].startsWith("--") ? argv[++i] : "true";
      out[k] = v;
    }
  }
  return out;
}

function expandHome(p) {
  if (!p) return "";
  const s = String(p).trim();
  if (s === "~") return os.homedir();
  if (s.startsWith("~/") || s.startsWith("~\\")) {
    return path.join(os.homedir(), s.slice(2));
  }
  return s;
}

function loadExternalConfig(explicitPath) {
  const candidates = [];
  if (explicitPath) candidates.push(expandHome(explicitPath));
  if (process.env.AI_HUB_CONFIG) candidates.push(expandHome(process.env.AI_HUB_CONFIG));
  candidates.push(
    path.join(__dirname, "..", "config.local.json"),
    path.join(__dirname, "config.local.json"),
    path.join(__dirname, "..", "config.json"),
    path.join(__dirname, "config.json")
  );
  for (const fp of candidates) {
    if (!fp || !fs.existsSync(fp)) continue;
    try {
      const parsed = JSON.parse(fs.readFileSync(fp, "utf8"));
      if (parsed && typeof parsed === "object") return { data: parsed, path: fp };
    } catch {}
  }
  return { data: {}, path: "" };
}

const args = parseArgs(process.argv.slice(2));
const IS_WIN = process.platform === "win32";
const IS_MAC = process.platform === "darwin";

const extCfg = loadExternalConfig(args.config);
const HOST_ID = (args.host || process.env.AI_HUB_HOST || (IS_WIN ? "WIN" : IS_MAC ? "MAC" : "LINUX")).toUpperCase();
const HUB_URL = (
  args.hub ||
  process.env.AI_HUB_URL ||
  extCfg.data?.daemon?.hub_url ||
  "http://127.0.0.1:8780"
).replace(/\/+$/, "");
const API_TOKEN = (args.token || process.env.AI_HUB_TOKEN || "").trim();
const SCAN_INTERVAL_MS = Number(args.interval || process.env.AI_HUB_SCAN_MS || 8000);
const RECENT_HOURS = Number(args["recent-hours"] || 24);
const MAX_PER_TOOL = Number(args["max-per-tool"] || 3);

function loadConfiguredRepos() {
  const envRepos = args.repos || process.env.AI_HUB_REPOS || "";
  if (envRepos) {
    try {
      const parsed = JSON.parse(envRepos);
      if (Array.isArray(parsed)) {
        return parsed
          .filter((r) => r && r.path)
          .map((r) => ({ name: r.name || path.basename(expandHome(r.path)), path: expandHome(r.path) }));
      }
    } catch {
      return envRepos
        .split(/[;,]/)
        .map((s) => expandHome(s))
        .filter(Boolean)
        .map((p) => ({ name: path.basename(p), path: p }));
    }
  }
  const byHost = extCfg.data?.daemon?.repos;
  if (byHost && typeof byHost === "object") {
    const list = byHost[HOST_ID] || byHost[IS_WIN ? "WIN" : IS_MAC ? "MAC" : "LINUX"] || [];
    if (Array.isArray(list)) {
      return list
        .filter((r) => r && r.path)
        .map((r) => ({ name: r.name || path.basename(expandHome(r.path)), path: expandHome(r.path) }));
    }
  }
  return [];
}

const DEFAULT_REPOS = loadConfiguredRepos();

let ws = null;
let reconnectDelay = 2000;
let scanTimer = null;

// In-memory incremental caches for near-zero-cost real token tracking
const agyTokenCache = new Map();   // conversationId -> { offset, rem, uncached_in, cached_in, out, turns, model }
const codexRolloutCache = new Map(); // rolloutPath -> { size, mtimeMs, usage }

function log(msg) {
  console.log(`[${new Date().toISOString()}] [${HOST_ID}] ${msg}`);
}

function getLanIp() {
  const nets = os.networkInterfaces();
  for (const list of Object.values(nets)) {
    for (const ni of list || []) {
      if (ni.family === "IPv4" && !ni.internal && /^(192\.168\.|10\.|172\.(1[6-9]|2\d|3[01])\.)/.test(ni.address)) {
        return ni.address;
      }
    }
  }
  for (const list of Object.values(nets)) {
    for (const ni of list || []) {
      if (ni.family === "IPv4" && !ni.internal) return ni.address;
    }
  }
  return "";
}

function sendWs(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(obj));
    return true;
  }
  return false;
}

// ---------- Read-Only Token Usage Readers ----------

function readAntigravityTokenUsage(conversationId) {
  if (!conversationId) return null;
  const tPath = path.join(
    os.homedir(),
    ".gemini",
    "antigravity",
    "brain",
    String(conversationId),
    ".system_generated",
    "logs",
    "transcript.jsonl"
  );
  if (!fs.existsSync(tPath)) return null;
  try {
    const st = fs.statSync(tPath);
    let entry = agyTokenCache.get(conversationId);
    if (!entry || st.size < entry.offset) {
      entry = { offset: 0, rem: "", uncached_in: 0, cached_in: 0, out: 0, turns: 0, model: "" };
      agyTokenCache.set(conversationId, entry);
    }
    if (st.size > entry.offset) {
      const len = st.size - entry.offset;
      const fd = fs.openSync(tPath, "r");
      try {
        const buf = Buffer.alloc(len);
        const bytesRead = fs.readSync(fd, buf, 0, len, entry.offset);
        entry.offset += bytesRead;
        const text = entry.rem + buf.subarray(0, bytesRead).toString("utf8");
        const lines = text.split(/\r?\n/);
        entry.rem = lines.pop() || "";
        for (const line of lines) {
          if (!line.trim()) continue;
          if (!line.includes("input_tokens") && !line.includes("output_tokens") && !line.includes("cache_read_tokens")) {
            continue;
          }
          try {
            const o = JSON.parse(line);
            const inp = Number(o.input_tokens || 0);
            const cache = Number(o.cache_read_tokens || 0);
            const out = Number(o.output_tokens || 0);
            if (inp > 0 || cache > 0 || out > 0) {
              entry.uncached_in += inp;
              entry.cached_in += cache;
              entry.out += out;
              entry.turns += 1;
            }
            if (o.model) entry.model = String(o.model);
          } catch {}
        }
      } finally {
        fs.closeSync(fd);
      }
    }
    const total = entry.uncached_in + entry.cached_in + entry.out;
    if (total <= 0) return null;
    return {
      total_tokens: total,
      effective_tokens: entry.uncached_in + entry.out,
      uncached_input_tokens: entry.uncached_in,
      cached_input_tokens: entry.cached_in,
      output_tokens: entry.out,
      turns: entry.turns,
      model: entry.model,
      source: "antigravity_transcript",
    };
  } catch {
    return null;
  }
}

function readCodexTokenUsage(rolloutPath, dbTokensUsed) {
  const fallbackTotal = Number(dbTokensUsed || 0);
  if (rolloutPath && fs.existsSync(rolloutPath)) {
    try {
      const st = fs.statSync(rolloutPath);
      const cached = codexRolloutCache.get(rolloutPath);
      if (cached && cached.size === st.size && cached.mtimeMs === st.mtimeMs) {
        return cached.usage;
      }
      const tailBytes = Math.min(st.size, 131072);
      const buf = Buffer.alloc(tailBytes);
      const fd = fs.openSync(rolloutPath, "r");
      try {
        fs.readSync(fd, buf, 0, tailBytes, st.size - tailBytes);
      } finally {
        fs.closeSync(fd);
      }
      const lines = buf.toString("utf8").split(/\r?\n/);
      let parsedUsage = null;
      for (let i = lines.length - 1; i >= 0; i--) {
        const line = lines[i];
        if (!line || !line.includes('"token_count"')) continue;
        try {
          const obj = JSON.parse(line);
          const payload = obj.payload || {};
          if (payload.type !== "token_count") continue;
          const totInfo = payload.info?.total_token_usage;
          if (!totInfo) continue;
          const inputTok = Number(totInfo.input_tokens || 0);
          const cachedTok = Number(totInfo.cached_input_tokens || 0);
          const outputTok = Number(totInfo.output_tokens || 0);
          const totalTok = Number(totInfo.total_tokens || inputTok + outputTok || fallbackTotal);
          const uncachedIn = Math.max(0, inputTok - cachedTok);
          const ratePct = payload.rate_limits?.primary?.used_percent;
          parsedUsage = {
            total_tokens: Math.max(totalTok, fallbackTotal),
            effective_tokens: uncachedIn + outputTok,
            uncached_input_tokens: uncachedIn,
            cached_input_tokens: cachedTok,
            output_tokens: outputTok,
            rate_limit_used_pct: typeof ratePct === "number" ? ratePct : null,
            source: "codex_rollout",
          };
          break;
        } catch {}
      }
      if (parsedUsage) {
        codexRolloutCache.set(rolloutPath, { size: st.size, mtimeMs: st.mtimeMs, usage: parsedUsage });
        return parsedUsage;
      }
    } catch {}
  }
  if (fallbackTotal <= 0) return null;
  return {
    total_tokens: fallbackTotal,
    effective_tokens: Math.round(fallbackTotal * 0.1),
    uncached_input_tokens: Math.round(fallbackTotal * 0.08),
    cached_input_tokens: Math.round(fallbackTotal * 0.9),
    output_tokens: Math.round(fallbackTotal * 0.02),
    estimated_effective: true,
    source: "codex_sqlite",
  };
}

// ---------- Read-Only Task Scanners (Real Task Names!) ----------

function decodeWorkspaceUri(rawJson) {
  if (!rawJson) return "";
  try {
    const arr = JSON.parse(rawJson);
    const first = Array.isArray(arr) ? arr[0] : "";
    if (!first || typeof first !== "string") return "";
    let p = decodeURIComponent(first.replace(/^file:\/\//i, ""));
    if (IS_WIN) {
      p = p.replace(/^\/([A-Za-z]:)/, "$1").replace(/\//g, "\\");
    }
    return p;
  } catch {
    return "";
  }
}

function cleanWinExtendedPath(p) {
  if (!p) return "";
  return String(p).replace(/^\\\\\?\\/, "").trim();
}

function cleanSnippet(text, maxLen = 64) {
  if (!text) return "";
  const firstLine = String(text)
    .replace(/\\n/g, "\n")
    .replace(/\\/g, "")
    .split(/\r?\n/)
    .map((s) => s.trim())
    .find((s) => s && !s.startsWith("# Files mentioned"));
  if (!firstLine) return "";
  return firstLine.length > maxLen ? firstLine.slice(0, maxLen) + "…" : firstLine;
}

function scanAntigravityTasks() {
  const dbPath = path.join(os.homedir(), ".gemini", "antigravity", "conversation_summaries.db");
  if (!fs.existsSync(dbPath)) return [];
  const cutoffMs = Date.now() - RECENT_HOURS * 3600 * 1000;
  const out = [];
  let db = null;
  try {
    db = new DatabaseSync(dbPath, { readOnly: true });
    const rows = db
      .prepare(
        `SELECT conversation_id, title, preview, workspace_uris, status, last_modified_time
         FROM conversation_summaries
         WHERE (parent_conversation_id = '' OR parent_conversation_id IS NULL)
           AND killed = 0
           AND title != ''
         ORDER BY last_modified_time DESC
         LIMIT 12`
      )
      .all();

    for (const r of rows) {
      const iso = String(r.last_modified_time || "").replace(" ", "T");
      const ts = Date.parse(iso);
      const isRunning = String(r.status || "").includes("RUNNING");
      if (!isRunning && (!Number.isFinite(ts) || ts < cutoffMs)) continue;

      const workdir = decodeWorkspaceUri(r.workspace_uris);
      const summary = cleanSnippet(r.preview, 72) || (workdir ? `目录：${workdir}` : "");
      const tokenUsage = readAntigravityTokenUsage(r.conversation_id);
      const meta = { updated_iso: Number.isFinite(ts) ? new Date(ts).toISOString() : "" };
      if (tokenUsage) meta.token_usage = tokenUsage;

      out.push({
        id: `${HOST_ID.toLowerCase()}-agy-${String(r.conversation_id).slice(0, 12)}`,
        host: HOST_ID,
        tool: "Antigravity",
        model: tokenUsage?.model || "",
        window_label: String(r.title).trim(),
        workdir,
        session_id: String(r.conversation_id),
        wake_mode: "gui_notify",
        status: isRunning ? "running" : "idle",
        summary,
        meta,
        source: "daemon",
      });
      if (out.length >= MAX_PER_TOOL) break;
    }
  } catch (err) {
    log(`Antigravity DB read skipped: ${err.message}`);
  } finally {
    try { db?.close(); } catch {}
  }
  return out;
}

function scanCodexTasks() {
  const dbPath = path.join(os.homedir(), ".codex", "state_5.sqlite");
  if (!fs.existsSync(dbPath)) return [];
  const cutoffSec = Math.floor(Date.now() / 1000) - RECENT_HOURS * 3600;
  const activeSec = Math.floor(Date.now() / 1000) - 180; // updated within 3 min -> running
  const out = [];
  let db = null;
  try {
    db = new DatabaseSync(dbPath, { readOnly: true });
    const rows = db
      .prepare(
        `SELECT id, name, title, preview, cwd, updated_at, model, tokens_used, rollout_path
         FROM threads
         WHERE archived = 0 AND updated_at >= ?
         ORDER BY updated_at DESC
         LIMIT 15`
      )
      .all(cutoffSec);

    for (const r of rows) {
      const rawName = (r.name || "").trim();
      const rawTitle = (r.title || "").trim();
      // Skip background guardian/automation noise and empty scratch tabs
      if (/^(Guardian review|Automation:)/i.test(rawName) || /^(Guardian review|Automation:)/i.test(rawTitle)) {
        continue;
      }
      const taskTitle = rawName || cleanSnippet(rawTitle, 44);
      if (!taskTitle) continue;
      // Skip one-off CLI config commands like `codex mcp add ...`
      if (/^codex mcp add\b/i.test(rawTitle) || /^Add home-ai-hub MCP/i.test(taskTitle)) continue;

      const cwd = cleanWinExtendedPath(r.cwd);
      const updatedSec = Number(r.updated_at || 0);
      const isRunning = updatedSec >= activeSec;
      const summary = cleanSnippet(r.preview || rawTitle, 72);
      const tokenUsage = readCodexTokenUsage(r.rollout_path, r.tokens_used);
      const meta = { updated_iso: updatedSec ? new Date(updatedSec * 1000).toISOString() : "" };
      if (tokenUsage) meta.token_usage = tokenUsage;

      out.push({
        id: `${HOST_ID.toLowerCase()}-codex-${String(r.id).slice(0, 12)}`,
        host: HOST_ID,
        tool: "Codex",
        model: String(r.model || ""),
        window_label: taskTitle,
        workdir: cwd,
        session_id: String(r.id),
        wake_mode: "codex_queue",
        status: isRunning ? "running" : "idle",
        summary: summary !== taskTitle ? summary : "",
        meta,
        source: "daemon",
      });
      if (out.length >= MAX_PER_TOOL) break;
    }
  } catch (err) {
    log(`Codex DB read skipped: ${err.message}`);
  } finally {
    try { db?.close(); } catch {}
  }
  return out;
}

// ---------- Process & UE & Git Scanners ----------

async function scanGitRepos() {
  const results = [];
  for (const repo of DEFAULT_REPOS) {
    if (!fs.existsSync(path.join(repo.path, ".git"))) continue;
    try {
      const { stdout } = await execFileAsync("git", ["-C", repo.path, "status", "--porcelain", "-b"], {
        timeout: 4000,
        windowsHide: true,
      });
      const lines = stdout.split(/\r?\n/).filter(Boolean);
      const head = lines[0] || "";
      const branchMatch = head.match(/^##\s+([^\s.]+)/);
      const aheadMatch = head.match(/ahead\s+(\d+)/);
      results.push({
        name: repo.name,
        path: repo.path,
        branch: branchMatch ? branchMatch[1] : "HEAD",
        dirty: Math.max(0, lines.length - 1),
        ahead: aheadMatch ? Number(aheadMatch[1]) : 0,
      });
    } catch {}
  }
  return results;
}

async function scanWindowsEnv() {
  const psScript = `
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'SilentlyContinue'
$procs = Get-CimInstance Win32_Process | Where-Object {
  $_.Name -match '^(UnrealEditor|Antigravity|ChatGPT)(\\.exe)?$'
} | Select-Object ProcessId, Name, CommandLine
$out = @()
foreach ($p in $procs) {
  $out += [PSCustomObject]@{ pid=[int]$p.ProcessId; name=[string]$p.Name; cmd=[string]$p.CommandLine }
}
$out | ConvertTo-Json -Compress -Depth 2
`;
  const ueProjects = [];
  let hasAgy = false;
  let hasCodex = false;
  try {
    const { stdout } = await execFileAsync(
      "pwsh",
      ["-NoProfile", "-NonInteractive", "-Command", psScript],
      { timeout: 6000, windowsHide: true }
    );
    const trimmed = stdout.trim();
    if (trimmed) {
      const parsed = JSON.parse(trimmed);
      const list = Array.isArray(parsed) ? parsed : [parsed];
      for (const p of list) {
        const lname = (p.name || "").toLowerCase();
        const cmd = p.cmd || "";
        if (lname.startsWith("unrealeditor")) {
          const m = cmd.match(/"([^"]+\.uproject)"|(\S+\.uproject)/i);
          const uproj = m ? (m[1] || m[2]) : "";
          const projDir = uproj ? path.dirname(uproj) : "UnrealEditor";
          ueProjects.push({ pid: p.pid, uproject: uproj, project_dir: projDir, title: path.basename(projDir) });
        } else if (lname.startsWith("antigravity") && !/--type=/.test(cmd)) {
          hasAgy = true;
        } else if (lname.startsWith("chatgpt") && !/--type=/.test(cmd)) {
          hasCodex = true;
        }
      }
    }
  } catch (err) {
    log(`Win env scan error: ${err.message}`);
  }
  return { ueProjects, hasAgy, hasCodex };
}

async function scanMacEnv() {
  let hasAgy = false;
  let hasCodex = false;
  try {
    const { stdout } = await execFileAsync("ps", ["-eo", "args"], { timeout: 4000 });
    hasAgy = /\/Applications\/Antigravity\.app\/Contents\/MacOS\/Antigravity\b/.test(stdout);
    hasCodex = /\/Applications\/ChatGPT\.app\/Contents\/MacOS\/ChatGPT\b/.test(stdout);
  } catch {}
  return { ueProjects: [], hasAgy, hasCodex };
}

async function scanLinuxEnv() {
  return { ueProjects: [], hasAgy: false, hasCodex: false };
}

async function runHostSync() {
  const [envInfo, repos] = await Promise.all([
    IS_WIN ? scanWindowsEnv() : (IS_MAC ? scanMacEnv() : scanLinuxEnv()),
    scanGitRepos(),
  ]);

  const agyTasks = scanAntigravityTasks();
  const codexTasks = scanCodexTasks();
  const agents = [...agyTasks, ...codexTasks];

  // If a desktop app is open but has zero recent tasks in DB, show one clean idle card
  if (envInfo.hasAgy && agyTasks.length === 0) {
    agents.push({
      id: `${HOST_ID.toLowerCase()}-agy-idle`,
      host: HOST_ID,
      tool: "Antigravity",
      window_label: "待命中（暂无进行中的任务）",
      workdir: "",
      wake_mode: "gui_notify",
      status: "idle",
      summary: "软件已打开，可直接对话",
      source: "daemon",
    });
  }
  if (envInfo.hasCodex && codexTasks.length === 0) {
    agents.push({
      id: `${HOST_ID.toLowerCase()}-codex-idle`,
      host: HOST_ID,
      tool: "Codex",
      window_label: "待命中（暂无进行中的任务）",
      workdir: "",
      wake_mode: "gui_notify",
      status: "idle",
      summary: "软件已打开，可直接对话",
      source: "daemon",
    });
  }

  sendWs({
    type: "host_sync",
    os_name: `${os.type()} ${os.release()} (${os.arch()})`,
    ip: getLanIp(),
    hostname: os.hostname(),
    metrics: {
      new_chat: IS_WIN && HOST_ID === "WIN" && canOpenChat(),
      freemem_mb: Math.round(os.freemem() / 1048576),
      totalmem_mb: Math.round(os.totalmem() / 1048576),
    },
    repos,
    ue_projects: envInfo.ueProjects,
    agents,
  });
}

// ---------- Native OS Notification & Delivery ----------

async function notifyDesktop(title, body) {
  const safeTitle = String(title).replace(/["'`$]/g, " ").slice(0, 80);
  const safeBody = String(body).replace(/[\r\n"'`$]+/g, " ").slice(0, 220);
  try {
    if (IS_WIN) {
      const ps = `
Add-Type -AssemblyName System.Windows.Forms
$n = New-Object System.Windows.Forms.NotifyIcon
$n.Icon = [System.Drawing.SystemIcons]::Information
$n.BalloonTipTitle = '${safeTitle.replace(/'/g, "''")}'
$n.BalloonTipText = '${safeBody.replace(/'/g, "''")}'
$n.Visible = $true
$n.ShowBalloonTip(6000)
Start-Sleep -Milliseconds 1500
$n.Dispose()
`;
      execFile("pwsh", ["-NoProfile", "-WindowStyle", "Hidden", "-Command", ps], { windowsHide: true });
    } else if (IS_MAC) {
      execFile("osascript", ["-e", `display notification "${safeBody}" with title "${safeTitle}" sound name "Glass"`]);
    }
  } catch {}
}

function buildWakePrompt(msg, targetAgent) {
  return [
    `[AIHUB 来信]`,
    `发件人: ${msg.from_label}`,
    `内容:`,
    msg.body_md,
    ``,
    `处理完请调用 home-ai-hub 的 hub_ack_and_reply(agent_id="${targetAgent.short_code || targetAgent.id}", message_id="${msg.id}", reply_body="...") 回传结果。`,
  ].join("\n");
}

function resolveCodexBin() {
  if (IS_WIN) return "pwsh";
  for (const cand of ["/opt/homebrew/bin/codex", "/usr/local/bin/codex"]) {
    if (fs.existsSync(cand)) return cand;
  }
  return "codex";
}

async function handleDelivery(pkt) {
  const { delivery_id: deliveryId, message: msg, target_agent: target } = pkt;
  const wakeMode = target.wake_mode || "gui_notify";
  const prompt = buildWakePrompt(msg, target);
  const cwd = target.workdir && fs.existsSync(target.workdir) ? target.workdir : os.homedir();

  log(`Delivery ${deliveryId} -> ${target.id} (${wakeMode})`);

  if (wakeMode === "codex_queue" && target.session_id) {
    try {
      const bin = resolveCodexBin();
      const args = IS_WIN
        ? [
            "-NoProfile",
            "-Command",
            "& codex queue --thread $env:AIHUB_CODEX_THREAD --message $env:AIHUB_CODEX_MSG --resume",
          ]
        : ["queue", "--thread", String(target.session_id), "--message", prompt, "--resume"];
      const env = IS_WIN
        ? {
            ...process.env,
            AIHUB_CODEX_THREAD: String(target.session_id),
            AIHUB_CODEX_MSG: prompt,
          }
        : process.env;
      const child = spawn(bin, args, { cwd, windowsHide: true, env, stdio: ["ignore", "pipe", "pipe"] });
      let errText = "";
      child.stderr?.on("data", (c) => {
        if (errText.length < 500) errText += String(c);
      });
      const code = await new Promise((res, rej) => {
        child.once("error", rej);
        child.once("close", res);
      });
      if (code === 0) {
        sendWs({
          type: "delivery_ack",
          delivery_id: deliveryId,
          state: "delivered",
          detail: "已直接入队唤醒 Codex 原任务会话",
        });
        return;
      }
      throw new Error(`exit ${code}${errText.trim() ? `: ${errText.trim().slice(0, 200)}` : ""}`);
    } catch (err) {
      log(`codex_queue fallback to desktop notify: ${err.message}`);
    }
  }

  await notifyDesktop(
    `AIHUB 新消息 → ${target.display_name}`,
    `${msg.from_label}: ${msg.body_md}`
  );
  sendWs({
    type: "delivery_ack",
    delivery_id: deliveryId,
    state: "notified_gui",
    detail: "已存入目标收件箱并弹桌面提醒",
  });
}

// ---------- Connection Loop ----------

function connect() {
  const wsBase = HUB_URL.replace(/^http/, "ws");
  const qs = API_TOKEN ? `?token=${encodeURIComponent(API_TOKEN)}` : "";
  const url = `${wsBase}/ws/daemon/${HOST_ID}${qs}`;
  log(`Connecting to ${url} (repos=${DEFAULT_REPOS.length}, cfg=${extCfg.path || "default"}) ...`);

  ws = new WebSocket(url);

  ws.addEventListener("open", () => {
    log("Connected to AIHUB!");
    reconnectDelay = 2000;
    runHostSync();
    if (scanTimer) clearInterval(scanTimer);
    scanTimer = setInterval(runHostSync, SCAN_INTERVAL_MS);
  });

  ws.addEventListener("message", async (ev) => {
    let pkt;
    try { pkt = JSON.parse(String(ev.data)); } catch { return; }
    if (pkt.type === "open_antigravity_chat" && IS_WIN && HOST_ID === "WIN") {
      await handleChatRequest(pkt, DEFAULT_REPOS, sendWs);
    } else if (pkt.type === "dispatch_delivery") {
      await handleDelivery(pkt);
    }
  });

  ws.addEventListener("close", () => {
    log(`Disconnected. Reconnecting in ${reconnectDelay / 1000}s...`);
    if (scanTimer) {
      clearInterval(scanTimer);
      scanTimer = null;
    }
    setTimeout(connect, reconnectDelay);
    reconnectDelay = Math.min(15000, Math.round(reconnectDelay * 1.5));
  });

  ws.addEventListener("error", (err) => {
    log(`WebSocket error: ${err.message || "connection failed"}`);
  });
}

connect();
