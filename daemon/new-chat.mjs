/** Open a new Windows Antigravity conversation. Never type into an existing editor. */
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { setTimeout as delay } from "node:timers/promises";

const summaries = path.join(homedir(), ".gemini", "antigravity", "conversation_summaries.db");
const desktop = path.join(process.env.LOCALAPPDATA || "", "Programs", "antigravity", "Antigravity.exe");
const normalize = p => path.win32.resolve(p).toLowerCase();
const sessionId = /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i;

export function canOpenChat() {
  return process.platform === "win32" && !!process.env.LOCALAPPDATA &&
    existsSync(desktop) && existsSync(summaries);
}

function openDesktop(url, cwd) {
  if (!canOpenChat()) throw new Error("本机 Anti 或会话索引不可用，请先在 Windows 打开 Anti。");
  return new Promise((resolve, reject) => {
    const child = spawn(desktop, [url], {
      cwd, shell: false, stdio: "ignore", windowsHide: true, detached: true,
    });
    child.once("error", reject);
    child.once("spawn", () => { child.unref(); resolve(); });
  });
}

function sameWorkspace(raw, directory) {
  try {
    const uri = new URL(JSON.parse(raw)[0]);
    if (uri.protocol !== "file:" || uri.host) return false;
    const p = decodeURIComponent(uri.pathname).replace(/^\/([A-Za-z]:)/, "$1");
    return path.win32.isAbsolute(p) && normalize(p) === normalize(directory);
  } catch { return false; }
}

/** The packet carries only a ticket and a workspace, never the task or attachments. */
export async function openConversation(packet, repos, {
  launch = openDesktop, index = summaries, pollMs = 600, timeoutMs = 110_000,
} = {}) {
  const { ticket, workdir } = packet;
  if (!/^chat_[a-f0-9]{32}$/.test(ticket)) throw new Error("无效会话编号");
  const repo = repos.find(r => typeof workdir === "string" &&
    path.win32.isAbsolute(workdir) && normalize(r.path) === normalize(workdir));
  if (!repo || !existsSync(repo.path)) throw new Error("该项目未配置在 Windows 本机目录清单中。");
  const db = new DatabaseSync(index, { readOnly: true });
  try {
    // Snapshot every id, not just the three recent chat cards shown on the board.
    const before = new Set(db.prepare("SELECT conversation_id FROM conversation_summaries")
      .all().map(r => r.conversation_id));
    const find = db.prepare(
      "SELECT conversation_id, workspace_uris FROM conversation_summaries " +
      "WHERE killed=0 AND COALESCE(parent_conversation_id,'')='' " +
      "AND (instr(preview,?)=1 OR instr(title,?)=1)"
    );
    const marker = "[" + ticket + "]";
    const prompt = marker + " " + repo.name + " 新聊天。请调用 home-ai-hub 的 hub_inbox，" +
      'agent_id 填 "' + ticket + '"。只按该信箱中已到达的任务办理。若正在登记，稍后再查。' +
      "收到后用返回的真实短号回复，勿使用其他窗口。";
    await launch("antigravity://open?prompt=" + encodeURIComponent(prompt), repo.path);
    const deadline = Date.now() + timeoutMs;
    do {
      const rows = find.all(marker, marker).filter(r => !before.has(r.conversation_id));
      if (rows.length > 1) throw new Error("发现多个同编号新聊天，未投递。");
      const row = rows[0];
      if (row && sessionId.test(row.conversation_id) && row.workspace_uris && row.workspace_uris !== "[]") {
        if (!sameWorkspace(row.workspace_uris, repo.path))
          throw new Error("新聊天的项目目录不匹配，未投递。请先在 Anti 选择对应项目。");
        return { session_id: row.conversation_id, workdir: repo.path };
      }
      await delay(pollMs);
    } while (Date.now() < deadline);
    throw new Error("未检测到对应的新聊天，未投递。请检查 Anti 是否停在草稿或项目选择页。");
  } finally { db.close(); }
}

// The desktop has a single draft surface. Never launch a second request on top of it.
let busy = false;
export async function handleChatRequest(packet, repos, reply, open = openConversation) {
  const result = { type: "new_chat_result", ticket: packet.ticket };
  if (busy) return reply({ ...result, error: "已有一个新聊天正在登记，请稍后再试。" });
  busy = true;
  try {
    const session = await open(packet, repos);
    reply({ ...result, ...session });
  } catch (err) {
    reply({ ...result, error: String(err.message).slice(0, 220) });
  } finally { busy = false; }
}
