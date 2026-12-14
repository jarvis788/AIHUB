#!/usr/bin/env node
/**
 * Zero-dependency MCP Stdio <-> Streamable HTTP Bridge for AIHUB.
 *
 * Allows any stdio-based MCP client (Antigravity, Codex, Claude Code, Gemini CLI)
 * to talk seamlessly to http://<your-hub>/ai/mcp.
 *
 * Usage:
 *   node mcp-bridge.mjs --url http://127.0.0.1:8780/ai/mcp [--agent W1] [--token ...]
 */

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i++) {
    if (argv[i].startsWith("--")) {
      const k = argv[i].slice(2);
      const v = argv[i + 1] && !argv[i + 1].startsWith("--") ? argv[++i] : "true";
      out[k] = v;
    }
  }
  return out;
}

const args = parseArgs(process.argv.slice(2));
const MCP_URL = args.url || process.env.AI_HUB_MCP_URL || "http://127.0.0.1:8780/ai/mcp";
const AGENT_ID = args.agent || process.env.AI_HUB_AGENT_ID || "";
const API_TOKEN = args.token || process.env.AI_HUB_TOKEN || "";

let sessionId = "";
let useLspFraming = false;
let rawBuf = Buffer.alloc(0);

function writeStdoutMessage(obj) {
  const json = JSON.stringify(obj);
  if (useLspFraming) {
    const bytes = Buffer.byteLength(json, "utf8");
    process.stdout.write(`Content-Length: ${bytes}\r\n\r\n${json}`);
  } else {
    process.stdout.write(json + "\n");
  }
}

async function forwardMessage(msg) {
  const headers = { "Content-Type": "application/json" };
  if (sessionId) headers["Mcp-Session-Id"] = sessionId;
  if (AGENT_ID) headers["X-Hub-Agent-Id"] = AGENT_ID;
  if (API_TOKEN) headers["X-Hub-Token"] = API_TOKEN;

  try {
    const res = await fetch(MCP_URL, {
      method: "POST",
      headers,
      body: JSON.stringify(msg),
    });
    const sid = res.headers.get("mcp-session-id");
    if (sid) sessionId = sid;
    if (res.status === 202) return;
    const text = await res.text();
    if (!text.trim()) return;
    const parsed = JSON.parse(text);
    writeStdoutMessage(parsed);
  } catch (err) {
    if (msg && msg.id !== undefined) {
      writeStdoutMessage({
        jsonrpc: "2.0",
        id: msg.id,
        error: { code: -32001, message: `AIHUB unreachable (${MCP_URL}): ${err.message}` },
      });
    }
  }
}

let queue = Promise.resolve();
let stdinEnded = false;
let pendingCount = 0;

function enqueueMessage(msg) {
  pendingCount++;
  queue = queue
    .then(() => forwardMessage(msg))
    .finally(() => {
      pendingCount--;
      if (stdinEnded && pendingCount === 0) {
        process.exit(0);
      }
    });
}

function drainBuffer() {
  while (rawBuf.length > 0) {
    // Detect LSP Content-Length framing
    const prefix = rawBuf.subarray(0, Math.min(32, rawBuf.length)).toString("ascii");
    if (/^Content-Length:/i.test(prefix)) {
      useLspFraming = true;
      const sepIdx = rawBuf.indexOf("\r\n\r\n");
      if (sepIdx === -1) return;
      const head = rawBuf.subarray(0, sepIdx).toString("ascii");
      const m = head.match(/Content-Length:\s*(\d+)/i);
      if (!m) {
        rawBuf = rawBuf.subarray(sepIdx + 4);
        continue;
      }
      const len = Number(m[1]);
      if (rawBuf.length < sepIdx + 4 + len) return;
      const bodyStr = rawBuf.subarray(sepIdx + 4, sepIdx + 4 + len).toString("utf8");
      rawBuf = rawBuf.subarray(sepIdx + 4 + len);
      try {
        enqueueMessage(JSON.parse(bodyStr));
      } catch {
        // ignore malformed
      }
      continue;
    }

    // Standard NDJSON framing
    const nlIdx = rawBuf.indexOf(0x0a);
    if (nlIdx === -1) return;
    const line = rawBuf.subarray(0, nlIdx).toString("utf8").trim();
    rawBuf = rawBuf.subarray(nlIdx + 1);
    if (!line) continue;
    try {
      enqueueMessage(JSON.parse(line));
    } catch {
      // ignore malformed
    }
  }
}

process.stdin.on("data", (chunk) => {
  rawBuf = Buffer.concat([rawBuf, chunk]);
  drainBuffer();
});

process.stdin.on("end", () => {
  stdinEnded = true;
  if (pendingCount === 0) process.exit(0);
});
