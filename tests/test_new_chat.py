"""Integration tests with a temporary Hub and a simulated Windows socket."""
import asyncio
import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from server.config import HubConfig
from server.db import HubDB
from server.http_server import HubHTTPServer
from server.hub_service import HubService
from server.mcp_handler import MCPHandler


class Windows:
    closed = False

    def __init__(self):
        self.packets = []

    async def send_json(self, packet):
        self.packets.append(packet)


class NewChat(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cfg = HubConfig(db_path=root / "test.db", uploads_dir=root / "uploads")
        self.db = HubDB(cfg.db_path)
        self.addCleanup(self.db.close)
        self.hub = HubService(cfg, self.db)
        self.mcp = MCPHandler(self.hub)
        self.http = HubHTTPServer(cfg, self.hub, self.mcp)
        self.win = Windows()
        self.hub.daemon_sockets["WIN"] = self.win
        self.db.upsert_host("WIN", online=True, metrics={"new_chat": True})
        self.db.upsert_project({"id": "demo-app", "name": "Demo App", "win_path": r"C:\Projects\DemoApp"})
        self.old = self.db.upsert_agent({"host": "WIN", "tool": "Antigravity", "project_id": "demo-app"})
        self.sender = self.db.upsert_agent({"host": "WIN", "tool": "Codex", "project_id": "demo-app"})
        self.params = dict(from_agent_id=self.sender["short_code"], project_id="demo-app",
                           title="评审界面", body_md="对照样稿，保留 @W1 原来的工作。")

    async def call(self, name="hub_new_chat", **data):
        args = {**self.params, **data} if name == "hub_new_chat" else data
        return await self.mcp._call_tool(name, args, "")

    async def result(self, ticket, host="WIN", **patch):
        payload = dict(type="new_chat_result", ticket=ticket, session_id=str(uuid.uuid4()),
                       workdir=r"c:\Projects\DemoApp")
        await self.hub.handle_daemon_event(host, {**payload, **patch})

    async def test_new_chat_attachments_short_code_inbox_and_reply(self):
        att = self.hub.save_upload_bytes("现场.png", b"sample", "image/png")
        res = await self.call(attachments=[att])
        ticket = res["thread_id"]
        self.assertEqual(res["state"], "opening_chat")
        self.assertEqual(self.win.packets, [dict(type="open_antigravity_chat", ticket=ticket,
                                                workdir=r"C:\Projects\DemoApp")])
        self.assertEqual(self.db.get_agent_inbox(self.old["id"]), [])
        waiter = asyncio.create_task(self.call("hub_inbox", agent_id=ticket))
        await asyncio.sleep(0.01)
        await self.result(ticket)
        receipt = await waiter
        self.assertNotEqual(receipt["agent"]["id"], self.old["id"])
        self.assertEqual(receipt["agent"]["display_name"], "评审界面")
        msg = receipt["items"][0]["message"]
        self.assertEqual(msg["attachments"], [att])
        self.assertEqual(msg["body_md"], self.params["body_md"])
        self.assertEqual(msg["to_agent_id"], receipt["agent"]["id"])
        original = self.db.get_message(msg["id"])
        self.assertEqual(original["deliveries"][0]["state"], "delivered")
        await self.result(ticket)  # repeated result cannot reroute
        self.assertEqual(self.db.get_message(msg["id"]), original)
        await self.call("hub_ack_and_reply", agent_id=receipt["agent"]["short_code"],
                        message_id=msg["id"], reply_body="已收到", expect_reply=False)
        self.assertEqual(self.db.get_message(msg["id"])["deliveries"][0]["state"], "read")
        self.assertEqual(self.db.get_agent_inbox(self.sender["id"])[0]["message"]["body_md"], "已收到")
        self.assertEqual(self.db.get_agent_inbox(self.old["id"]), [])

    async def test_approval_required_before_any_desktop_request(self):
        res = await self.call(body_md="git push")
        self.assertEqual(res["state"], "awaiting_approval")
        self.assertEqual(self.win.packets, [])
        msg = await self.hub.approve_message(res["message"]["id"])
        self.assertEqual(msg["deliveries"][0]["state"], "opening_chat")
        self.assertEqual(len(self.win.packets), 1)
        await self.result(res["thread_id"])
        self.assertEqual((await self.call("hub_inbox", agent_id=res["thread_id"]))["unread_count"], 1)

    async def test_rejection_and_pause_never_launch(self):
        res = await self.call(msg_type="APPROVAL")
        await self.hub.reject_message(res["message"]["id"])
        self.db.update_settings({"routing_mode": "paused"})
        self.assertEqual((await self.call())["state"], "queued_paused")
        self.assertFalse(any(p["type"] == "open_antigravity_chat" for p in self.win.packets))

    async def test_wrong_host_and_project_and_late_response(self):
        res = await self.call()
        key = res["thread_id"]
        await self.result(key, host="MAC")
        self.assertIn(key, self.hub._opening)
        await self.result(key, workdir=r"D:\Other")
        await self.result(key)
        msg = self.db.get_message(res["message"]["id"])
        self.assertEqual(msg["deliveries"][0]["state"], "failed")
        with self.assertRaisesRegex(ValueError, "不匹配"):
            await self.call("hub_inbox", agent_id=key)
        self.assertEqual(len(self.db.list_agents()), 2)

    async def test_missing_client_invalid_project_and_ambiguous_targets(self):
        for patch in ({"project_id":"general"}, {"from_agent_id":"human"}, {"thread_id":"old"},
                      {"to_agent_id":"W1"}, {"title":" "}, {"body_md":" "}, {"host":"MAC"},
                      {"attachments":[{"url":"https://example.invalid/a"}]}):
            with self.assertRaises(ValueError):
                await self.call(**patch)
        self.db.upsert_host("WIN", online=True, metrics={})
        with self.assertRaisesRegex(ValueError, "离线"):
            await self.call()
        self.hub.daemon_sockets.clear()
        with self.assertRaisesRegex(ValueError, "离线"):
            await self.call()
        self.assertEqual(self.win.packets, [])
        self.assertEqual(self.db.list_messages(), [])

    async def test_failure_timeout_busy_and_recovery(self):
        first = await self.call()
        with self.assertRaisesRegex(ValueError, "正在登记"):
            await self.call()
        await self.result(first["thread_id"], error="未打开")
        self.assertEqual(self.db.get_message(first["message"]["id"])["deliveries"][0]["detail"], "未打开")
        second = await self.call()
        self.hub._chat_timeout(second["thread_id"])
        await asyncio.gather(*self.hub._bg_tasks)
        self.assertIn("超时", self.db.get_message(second["message"]["id"])["deliveries"][0]["detail"])
        third = await self.call()
        self.db.expire_interrupted_chats()
        await self.result(third["thread_id"])
        self.assertEqual(self.db.get_message(third["message"]["id"])["deliveries"][0]["state"], "failed")
        self.assertEqual(self.db.get_agent_inbox(self.old["id"]), [])

    async def test_http_and_mcp_entrypoints(self):
        payload = {k:v for k,v in self.params.items() if k != "from_agent_id"}
        headers = {"content-type":"application/json", "origin":"http://localhost", "host":"localhost"}
        async def post(path, data, **extra):
            status, _, raw = await self.http._route_http(
                "POST", path, {}, {**headers, **extra}, json.dumps(data).encode(), "127.0.0.1")
            return status, json.loads(raw)
        self.assertEqual((await post("/api/new-chat", payload, origin="http://elsewhere"))[0],403)
        self.assertEqual((await post("/ai/mcp", [{"method":"tools/call","params":{"name":"hub_new_chat"}}],
                                     origin="http://elsewhere"))[0],403)
        status, msg = await post("/api/new-chat",payload)
        self.assertEqual((status,msg["from_agent_id"]), (202,"human"))
        await self.result(msg["thread_id"])
        status, data = await post("/ai/mcp", dict(jsonrpc="2.0", id=1, method="tools/call",
                                                 params=dict(name="hub_new_chat",arguments=self.params)))
        self.assertEqual(status,200)
        self.assertFalse(data["result"]["isError"])
        res = json.loads(data["result"]["content"][0]["text"])
        self.assertNotEqual(msg["thread_id"],res["thread_id"])
        self.assertEqual(res["state"],"opening_chat")
        await self.result(res["thread_id"])

    async def test_macbook_air_sender_and_windows_disconnect(self):
        sender = self.db.upsert_agent({"host":"MBA", "tool":"Codex", "project_id":"demo-app"})
        self.assertTrue(sender["short_code"].startswith("B"))
        res = await self.call(from_agent_id=sender["short_code"])
        self.assertEqual(res["message"]["from_agent_id"],sender["id"])
        await self.hub.detach_daemon("WIN", self.win)
        await self.result(res["thread_id"])
        delivery = self.db.get_message(res["message"]["id"])["deliveries"][0]
        self.assertEqual(delivery["state"],"failed")
        self.assertIn("断开", delivery["detail"])
        self.assertEqual(self.db.get_agent_inbox(self.old["id"]),[])

    async def test_loopback_rest_websocket_and_mcp(self):
        self.hub.daemon_sockets.clear()
        self.db.upsert_host("WIN",online=False)
        cfg = self.http.config
        cfg.host, cfg.port = "127.0.0.1", 0
        folder = str(cfg.db_path.parent)
        self.db.upsert_project({"id":"fixture","name":"试验项目","win_path":folder})
        await self.http.start()
        self.addAsyncCleanup(self.http.stop)
        port = self.http._server.sockets[0].getsockname()[1]
        proc = await asyncio.create_subprocess_exec(
            "node","--no-warnings",str(ROOT / "tests/new-chat-wire.mjs"),
            f"http://127.0.0.1:{port}",folder,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=12)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        self.assertEqual(proc.returncode, 0, err.decode("utf8","replace"))
        self.assertIn(b"round trip passed", out)


if __name__ == "__main__":
    unittest.main()
