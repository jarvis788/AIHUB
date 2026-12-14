#!/usr/bin/env node
/**
 * AIHUB CLI helper (Zero Dependencies).
 * Handy for humans, shell scripts, and Claude Code Stop/SessionStart Hooks.
 *
 * Examples:
 *   node hub-cli.mjs status --hub http://127.0.0.1:8780
 *   node hub-cli.mjs register --host MAC --tool Claude --alias "Mac-Reviewer" --workdir "$PWD"
 *   node hub-cli.mjs send --from M1 --to W1 --type TASK --body "Please run unit tests"
 *   node hub-cli.mjs new-chat --from W1 --project demo-app --title "Review UI" --body "Please review mockup"
 *   node hub-cli.mjs inbox --agent W1
 *   node hub-cli.mjs upload --file ./shot.png
 */

import fs from "node:fs";
import path from "node:path";

const args = process.argv.slice(2);
const cmd = args[0] || "status";
const flags = {};
for (let i = 1; i < args.length; i++) {
  if (args[i].startsWith("--")) {
    const k = args[i].slice(2);
    const v = args[i + 1] && !args[i + 1].startsWith("--") ? args[++i] : "true";
    flags[k] = v;
  }
}

const HUB = (flags.hub || process.env.AI_HUB_URL || "http://127.0.0.1:8780").replace(/\/+$/, "");
const TOKEN = (flags.token || process.env.AI_HUB_TOKEN || "").trim();

async function req(p, method = "GET", body = null, extraHeaders = {}) {
  const headers = { ...extraHeaders };
  if (TOKEN) headers["X-Hub-Token"] = TOKEN;
  if (body && !(body instanceof Uint8Array)) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  const res = await fetch(`${HUB}${p}`, { method, headers, body });
  const text = await res.text();
  if (!res.ok) throw new Error(`HTTP ${res.status}: ${text}`);
  return text ? JSON.parse(text) : {};
}

async function main() {
  if (cmd === "status") {
    const snap = await req("/api/snapshot");
    console.log(`=== AIHUB (${HUB}) ===`);
    console.log("主机:", snap.hosts.map((h) => `${h.host_id}:${h.online ? "在线" : "离线"}`).join(" | ") || "无");
    console.log("互斥锁:", snap.locks.map((l) => `${l.resource}(${l.owner_label})`).join(" | ") || "无");
    console.log("待拍板:", snap.pending_approvals.length);
    console.log("\nAI 窗口:");
    for (const a of snap.agents) {
      console.log(`  [#${a.short_code}] ${a.host}·${a.tool} | ${a.display_name} | ${a.status} | 未读:${a.unread_count} | ${a.workdir}`);
    }
    return;
  }

  if (cmd === "register") {
    const ag = await req("/api/agents", "POST", {
      host: (flags.host || (process.platform === "win32" ? "WIN" : "MAC")).toUpperCase(),
      tool: flags.tool || "CLI",
      alias: flags.alias || "",
      role: flags.role || "",
      workdir: flags.workdir || process.cwd(),
      project_id: flags.project || "",
      session_id: flags.session || "",
      wake_mode: flags["wake-mode"] || "gui_notify",
      status: flags.status || "idle",
      summary: flags.summary || "",
      source: "cli",
    });
    console.log(JSON.stringify(ag, null, 2));
    return;
  }

  if (cmd === "new-chat") {
    if (flags.to || flags.thread || flags.task) throw new Error("新聊天不使用原窗口或线程。");
    if (!flags.project || !flags.title || !flags.body)
      throw new Error("请填写 --project、--title 和 --body。");
    const msg = await req("/api/new-chat", "POST", {
      project_id: flags.project, title: flags.title, body_md: flags.body,
      from_agent_id: flags.from || "human", msg_type: flags.type || "TASK",
      expect_reply: !flags["no-reply"],
    });
    console.log(JSON.stringify(msg, null, 2));
    return;
  }

  if (cmd === "send") {
    const msg = await req("/api/messages", "POST", {
      from_agent_id: flags.from || "human",
      to_agent_id: flags.to || "",
      project_id: flags.project || "",
      task_id: flags.task || "",
      thread_id: flags.thread || "",
      msg_type: (flags.type || "CHAT").toUpperCase(),
      body_md: flags.body || "",
      expect_reply: flags["no-reply"] ? false : true,
    });
    console.log(JSON.stringify(msg, null, 2));
    return;
  }

  if (cmd === "inbox") {
    const agent = flags.agent;
    if (!agent) throw new Error("--agent is required");
    const res = await req(`/api/agents/${encodeURIComponent(agent)}/inbox`);
    console.log(JSON.stringify(res, null, 2));
    return;
  }

  if (cmd === "hook-check") {
    const agent = flags.agent || process.env.AI_HUB_AGENT_ID;
    if (!agent) return;
    const res = await req(`/api/agents/${encodeURIComponent(agent)}/inbox`);
    if (res.items && res.items.length > 0) {
      console.log(`[AIHUB] 你有 ${res.items.length} 条未读跨AI消息，请调用 hub_inbox(agent_id="${agent}") 查看。`);
    }
    return;
  }

  if (cmd === "upload") {
    const fp = flags.file;
    if (!fp) throw new Error("--file is required");
    const bytes = fs.readFileSync(fp);
    const att = await req("/api/uploads", "POST", bytes, {
      "Content-Type": "application/octet-stream",
      "X-Filename": encodeURIComponent(path.basename(fp)),
    });
    console.log(JSON.stringify({ ...att, full_url: `${HUB}${att.url}` }, null, 2));
    return;
  }

  console.error("Unknown command. Use: status | register | send | new-chat | inbox | hook-check | upload");
  process.exit(1);
}

main().catch((err) => {
  console.error(err.message);
  process.exit(1);
});
