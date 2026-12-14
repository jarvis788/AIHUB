// Real read-only SQLite polling against a temporary fixture. Never opens the desktop.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync, rmdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { randomUUID } from "node:crypto";
import { DatabaseSync } from "node:sqlite";
import { openConversation, handleChatRequest } from "../daemon/new-chat.mjs";

const ticket = "chat_" + "a".repeat(32);
function fixture(t) {
  const dir = mkdtempSync(join(tmpdir(), "hub-chat-"));
  const index = join(dir, "summaries.db");
  const db = new DatabaseSync(index);
  t.after(() => { db.close(); rmSync(index); rmdirSync(dir); });
  db.exec("CREATE TABLE conversation_summaries(conversation_id,title,preview,workspace_uris,killed,parent_conversation_id)");
  const insert = db.prepare("INSERT INTO conversation_summaries VALUES(?,?,?,?,?,?)");
  const add = (id, text, cwd=dir, killed=0, parent="") =>
    insert.run(id, "新聊天", text, JSON.stringify([pathToFileURL(cwd).href]), killed, parent);
  const packet = { ticket, workdir: dir, body_md: "must-not-leak", attachments: [{name: "secret"}] };
  const run = (launch, patch = {}) => openConversation({ ...packet, ...patch }, [{name:"项目 A",path:dir}],
    {launch,index,pollMs:5,timeoutMs:100});
  return { dir, add, run };
}

test("correlates just the new parent in the right folder; no task content in link", async t => {
  const { dir, add, run } = fixture(t);
  const id = randomUUID();
  add(randomUUID(), "[" + ticket + "] old");
  const result = await run(async (url, cwd) => {
    const link = new URL(url);
    assert.equal(link.protocol, "antigravity:");
    assert.equal(link.host, "open");
    assert.equal(cwd, dir);
    const seed = link.searchParams.get("prompt");
    assert.ok(seed.startsWith("[" + ticket + "]"));
    assert.match(seed, /hub_inbox/);
    assert.doesNotMatch(seed, /secret|must-not-leak/);
    add(randomUUID(), "unrelated new conversation");
    add(randomUUID(), seed, dir, 1);
    add(randomUUID(), seed, dir, 0, "parent");
    setTimeout(() => add(id, seed), 15);
  });
  assert.deepEqual(result, { session_id: id, workdir: dir });
});

test("rejects bad marker and unlisted project before launching", async t => {
  const { run, dir } = fixture(t);
  await assert.rejects(run(assert.fail,{ticket:"open"}),/无效/);
  await assert.rejects(run(assert.fail,{workdir:join(dir,"other")}),/目录清单/);
});

test("never chooses a different project", async t => {
  const { run, add, dir } = fixture(t);
  await assert.rejects(run(() => add(randomUUID(), "["+ticket+"]",join(dir,"other"))),/不匹配/);
});

test("does not guess between two matching sessions", async t => {
  const { run, add } = fixture(t);
  await assert.rejects(run(() => {
    add(randomUUID(), "["+ticket+"]");
    add(randomUUID(), "["+ticket+"]");
  }), /多个/);
});

test("timeout if only a previous session or a non-matching draft exists", async t => {
  const { run, add } = fixture(t);
  add(randomUUID(), "["+ticket+"]");
  await assert.rejects(run(() => add(randomUUID(), "other")), /未检测到/);
});

test("one live launch at a time, with a controlled error if the app is unavailable", async () => {
  const results = [];
  let release;
  const first = handleChatRequest({ticket}, [], x=>results.push(x),
    () => new Promise((_, reject) => { release = reject; }));
  await handleChatRequest({ticket:"second"}, [], x=>results.push(x), assert.fail);
  release(new Error("test app not installed"));
  await first;
  assert.match(results[0].error, /正在登记/);
  assert.equal(results[1].error, "test app not installed");
});
