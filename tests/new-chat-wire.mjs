// Isolated round trip: real REST, WS, MCP and local DB. The desktop launch is a fixture.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { DatabaseSync } from "node:sqlite";
import { pathToFileURL } from "node:url";
import { join } from "node:path";
import { handleChatRequest, openConversation } from "../daemon/new-chat.mjs";

const [base, dir] = process.argv.slice(2);
assert.match(base, /^http:\/\/127\.0\.0\.1:\d+$/);
const index = join(dir, "fake-anti.db");
const db = new DatabaseSync(index);
db.exec("CREATE TABLE conversation_summaries(conversation_id,title,preview,workspace_uris,killed,parent_conversation_id)");
const post = async (path, args) => {
  const r = await fetch(base + path, {
    method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(args),
  });
  const data = await r.json();
  assert.ok(r.ok, JSON.stringify(data));
  return data;
};
const mcp = async (name, args) => {
  const response = await post("/ai/mcp", {
    jsonrpc:"2.0", id:1, method:"tools/call", params:{name,arguments:args},
  });
  assert.equal(response.result.isError, false, JSON.stringify(response));
  return JSON.parse(response.result.content[0].text);
};
const socket = new WebSocket(base.replace("http:", "ws:") + "/ws/daemon/WIN");
const send = packet => socket.send(JSON.stringify(packet));
const echo = new Promise((resolve,reject) => {
  socket.onerror = reject;
  socket.onmessage = async event => {
    try {
      const pkt = JSON.parse(event.data);
      if (pkt.type === "welcome") {
        send({type:"host_sync",metrics:{new_chat:true},agents:[]});
        return;
      }
      if (pkt.type !== "open_antigravity_chat") return;
      assert.deepEqual(Object.keys(pkt).sort(), ["ticket","type","workdir"]);
      assert.equal(pkt.workdir, dir);
      const sid = randomUUID();
      const launch = async url => {
        const seed = new URL(url).searchParams.get("prompt");
        assert.ok(seed.startsWith("[" + pkt.ticket + "]"));
        db.prepare("INSERT INTO conversation_summaries VALUES(?,?,?,?,0,'')")
          .run(sid, "收信", seed, JSON.stringify([pathToFileURL(dir).href]));
      };
      await handleChatRequest(pkt, [{name:"试验项目",path:dir}], send,
        (p, repos) => openConversation(p, repos, {index, launch}));
      resolve({ticket:pkt.ticket,sid});
    } catch (e) { reject(e); }
  };
});
try {
  for(let i=0; i<60; i++) {
    const snap = await (await fetch(base + "/api/snapshot")).json();
    if (snap.hosts.some(h=>h.host_id==="WIN" && h.metrics.new_chat)) break;
    await new Promise(r=>setTimeout(r,30));
  }
  const attachment = await post("/api/uploads", {filename:"现场.png",content_base64:"YWJj"});
  const msg = await post("/api/new-chat", {
    title:"核对标牌",body_md:"保留红色",project_id:"fixture",attachments:[attachment],
  });
  const opened = await echo;
  assert.equal(msg.thread_id,opened.ticket);
  const inbox = await mcp("hub_inbox",{agent_id:opened.ticket});
  assert.equal(inbox.agent.id,"win-agy-"+opened.sid.slice(0,12));
  assert.equal(inbox.items[0].message.body_md,"保留红色");
  assert.deepEqual(inbox.items[0].message.attachments,[attachment]);
  const ack = await mcp("hub_ack_and_reply",{agent_id:inbox.agent.short_code,message_id:msg.id,expect_reply:false});
  assert.equal(ack.marked_read,1);
  const read = await mcp("hub_read_thread",{thread_id:msg.thread_id});
  assert.equal(read.messages[0].deliveries[0].state,"read");
  console.log("WS/MCP round trip passed");
} finally {
  db.close();
  socket.close();
}
