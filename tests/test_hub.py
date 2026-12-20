"""End-to-end automated test suite for AIHUB (REST, WS, MCP, Guardrails, Token Monitor, Locks, Uploads)."""

from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.config import HubConfig
from server.db import HubDB
from server.http_server import HubHTTPServer
from server.hub_service import HubService
from server.mcp_handler import MCPHandler


def http_req(url: str, method: str = "GET", body=None, headers=None):
    hdrs = dict(headers or {})
    data = None
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        else:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            parsed = json.loads(raw.decode("utf-8")) if "json" in ctype and raw else raw
            return resp.status, dict(resp.headers), parsed
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            parsed = raw
        return e.code, dict(e.headers), parsed


async def run_all_tests() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        cfg = HubConfig(
            host="127.0.0.1",
            port=18789,
            db_path=tmp_path / "test.db",
            uploads_dir=tmp_path / "uploads",
            static_dir=ROOT / "server" / "static",
        )
        db = HubDB(cfg.db_path, config=cfg)
        hub = HubService(cfg, db)
        mcp = MCPHandler(hub)
        srv = HubHTTPServer(cfg, hub, mcp)
        await srv.start()
        base = f"http://{cfg.host}:{cfg.port}"

        loop = asyncio.get_running_loop()

        def call(path: str, method="GET", body=None, headers=None):
            return loop.run_in_executor(None, http_req, base + path, method, body, headers)

        try:
            # 1. Health & Static UI
            st, _, health = await call("/api/health")
            assert st == 200 and health["ok"] is True and health["service"] == "aihub", f"Health failed: {health}"

            st, _, html = await call("/ai/")
            assert st == 200 and b"AIHUB" in html, "Index HTML missing"

            st, _, js = await call("/ai/app.js")
            assert st == 200 and b"connectWS" in js, "app.js missing"

            # Create a demo project via REST API
            st, _, proj = await call(
                "/api/projects",
                "POST",
                {
                    "id": "demo-app",
                    "name": "Demo App",
                    "win_path": r"C:\Projects\DemoApp",
                    "mac_path": "~/projects/demo-app",
                    "match_keywords": ["demo-app", "demoapp"],
                },
            )
            assert st == 201 and proj["id"] == "demo-app", f"Create project failed: {proj}"

            # 2. MCP initialize & tools/list
            st, hdrs, init_res = await call(
                "/ai/mcp",
                "POST",
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "clientInfo": {"name": "pytest", "version": "1.0"},
                    },
                },
            )
            assert st == 200 and init_res["result"]["serverInfo"]["name"] == "aihub"
            sid = hdrs.get("Mcp-Session-Id", "")
            assert sid, "Missing Mcp-Session-Id header"

            st, _, list_res = await call(
                "/ai/mcp",
                "POST",
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {"Mcp-Session-Id": sid},
            )
            tool_names = {t["name"] for t in list_res["result"]["tools"]}
            assert {"hub_register", "hub_send_message", "hub_new_chat", "hub_inbox", "hub_lock", "hub_export_markdown"} <= tool_names

            # 3. Register cross-PC agents (including a custom dynamic host name!)
            async def mcp_call(tool_name: str, arguments: dict):
                s, _, r = await call(
                    "/ai/mcp",
                    "POST",
                    {
                        "jsonrpc": "2.0",
                        "id": 99,
                        "method": "tools/call",
                        "params": {"name": tool_name, "arguments": arguments},
                    },
                    {"Mcp-Session-Id": sid},
                )
                assert s == 200 and r["result"]["isError"] is False, f"MCP {tool_name} failed: {r}"
                return json.loads(r["result"]["content"][0]["text"])

            mac_reg = await mcp_call(
                "hub_register",
                {
                    "host": "MAC",
                    "tool": "Claude",
                    "alias": "Mac-总控设计",
                    "workdir": "~/projects/demo-app",
                    "wake_mode": "claude_resume",
                    "session_id": "mac-sess-001",
                    "status": "running",
                },
            )
            win_reg = await mcp_call(
                "hub_register",
                {
                    "host": "WIN",
                    "tool": "Codex",
                    "alias": "Win-客户端开发",
                    "workdir": r"C:\Projects\DemoApp",
                    "wake_mode": "codex_queue",
                    "session_id": "win-thread-002",
                    "status": "idle",
                },
            )
            dev_reg = await mcp_call(
                "hub_register",
                {
                    "host": "DEVBOX",
                    "tool": "Codex",
                    "alias": "Linux-构建机",
                    "workdir": "/srv/demo-app",
                    "status": "idle",
                },
            )
            m1 = mac_reg["agent"]["short_code"]
            w1 = win_reg["agent"]["short_code"]
            d1 = dev_reg["agent"]["short_code"]
            assert (m1, w1, d1) == ("M1", "W1", "D1"), (m1, w1, d1)
            assert mac_reg["agent"]["project_id"] == "demo-app"
            assert win_reg["agent"]["project_id"] == "demo-app"
            assert dev_reg["agent"]["project_id"] == "demo-app"

            # 4. Create task & send cross-AI message
            task_res = await mcp_call(
                "hub_upsert_task",
                {
                    "project_id": "demo-app",
                    "code": "T99",
                    "title": "验证跨机 AI 自动协作",
                    "owner_agent_id": win_reg["agent"]["id"],
                    "spec_md": "检查构建并回传截图",
                    "checklist": [{"text": "跑回归", "done": True}, {"text": "传对比图", "done": False}],
                },
            )
            task_id = task_res["task"]["id"]
            thread_id = task_res["task"]["thread_id"]

            # 5. Upload PNG attachment via MCP
            tiny_png = base64.b64encode(
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
            ).decode("ascii")
            up_res = await mcp_call(
                "hub_upload_attachment",
                {"filename": "check.png", "content_base64": tiny_png},
            )
            att = up_res["attachment"]
            st, _, img_bytes = await call(att["url"])
            assert st == 200 and img_bytes.startswith(b"\x89PNG"), "Uploaded image not retrievable"

            # 6. Sensitive keyword guardrail still triggers approval gate
            sens_res = await mcp_call(
                "hub_send_message",
                {
                    "from_agent_id": m1,
                    "to_agent_id": w1,
                    "task_id": task_id,
                    "msg_type": "TASK",
                    "body_md": "请执行 git push 把改动推到远程",
                },
            )
            sens_msg = sens_res["message"]
            assert sens_msg["approval_status"] == "pending", f"Expected sensitive block: {sens_msg}"
            assert "git push" in sens_msg["approval_reason"]

            st, _, approved = await call(f"/api/messages/{sens_msg['id']}/approve", "POST", {})
            assert st == 200 and approved["approval_status"] == "approved"

            # 7. Default max_auto_hops == 0 -> unlimited direct pass-through (10 consecutive turns!)
            st, _, cur_settings = await call("/api/settings")
            assert st == 200 and cur_settings["max_auto_hops"] == 0, cur_settings
            for i in range(1, 11):
                frm, to = (m1, w1) if i % 2 == 1 else (w1, m1)
                r = await mcp_call(
                    "hub_send_message",
                    {
                        "from_agent_id": frm,
                        "to_agent_id": to,
                        "thread_id": thread_id,
                        "msg_type": "CHAT",
                        "body_md": f"连续直通互聊第 {i} 轮",
                        "expect_reply": True,
                    },
                )
                assert r["message"]["approval_status"] == "not_required", f"Hop {i} should pass directly: {r}"

            # Optional opt-in hop cap still works when explicitly set > 0, then restore to 0
            st, _, updated_set = await call("/api/settings", "PATCH", {"max_auto_hops": 12})
            assert st == 200 and updated_set["max_auto_hops"] == 12
            st, _, updated_set = await call("/api/settings", "PATCH", {"max_auto_hops": 0})
            assert st == 200 and updated_set["max_auto_hops"] == 0

            # 8. Token Monitor: baseline zero false alerts, unattended burn, spike, cooldown, escalation, global 1h, quota %
            pushed = []

            async def fake_notifier(tm_cfg, title, body, details):
                pushed.append({"title": title, "body": body, "details": details})
                return True, "bark", "Bark HTTP 200"

            hub.token_monitor.notifier = fake_notifier
            t0 = time.time()

            # Cold start with 50M existing tokens -> must NOT trigger any false alert
            w_agent = db.get_agent(win_reg["agent"]["id"])
            w_agent["meta"] = {
                "token_usage": {
                    "total_tokens": 50_000_000,
                    "effective_tokens": 2_000_000,
                    "output_tokens": 500_000,
                    "rate_limit_used_pct": 60.0,
                }
            }
            alerts0 = await hub.token_monitor.ingest_host_agents("WIN", [w_agent], now_epoch=t0)
            assert alerts0 == [] and len(pushed) == 0, f"Cold start false alert: {pushed}"

            # Normal small burn (+20K eff) -> still no alert
            w_agent["meta"]["token_usage"]["total_tokens"] = 50_200_000
            w_agent["meta"]["token_usage"]["effective_tokens"] = 2_020_000
            w_agent["meta"]["token_usage"]["output_tokens"] = 505_000
            alerts1 = await hub.token_monitor.ingest_host_agents("WIN", [w_agent], now_epoch=t0 + 30)
            assert alerts1 == [] and len(pushed) == 0, f"Small burn false alert: {pushed}"

            # Unattended auto-chat burn: thread already has 10 auto_hops >= 6, burn reaches +160K eff -> unattended_burn!
            w_agent["meta"]["token_usage"]["total_tokens"] = 52_000_000
            w_agent["meta"]["token_usage"]["effective_tokens"] = 2_160_000
            w_agent["meta"]["token_usage"]["output_tokens"] = 540_000
            alerts2 = await hub.token_monitor.ingest_host_agents("WIN", [w_agent], now_epoch=t0 + 60)
            assert len(alerts2) == 1 and alerts2[0]["rule_id"] == "unattended_burn", alerts2

            # Cooldown prevents duplicate unattended alert on slight extra burn (+10K)
            w_agent["meta"]["token_usage"]["total_tokens"] = 52_100_000
            w_agent["meta"]["token_usage"]["effective_tokens"] = 2_170_000
            alerts3 = await hub.token_monitor.ingest_host_agents("WIN", [w_agent], now_epoch=t0 + 90)
            assert alerts3 == [], f"Cooldown failed: {alerts3}"

            # Spike burn (+350K total in 10m) + Codex quota hits 82% -> triggers agent_spike AND rate_limit_80!
            w_agent["meta"]["token_usage"]["total_tokens"] = 54_000_000
            w_agent["meta"]["token_usage"]["effective_tokens"] = 2_350_000
            w_agent["meta"]["token_usage"]["output_tokens"] = 600_000
            w_agent["meta"]["token_usage"]["rate_limit_used_pct"] = 82.0
            alerts4 = await hub.token_monitor.ingest_host_agents("WIN", [w_agent], now_epoch=t0 + 120)
            rule_ids4 = {a["rule_id"] for a in alerts4}
            assert "agent_spike" in rule_ids4 and "rate_limit_80" in rule_ids4, rule_ids4

            # Escalation (>2x spike) + global 1h threshold (+1.6M eff) -> triggers global_hourly!
            w_agent["meta"]["token_usage"]["total_tokens"] = 70_000_000
            w_agent["meta"]["token_usage"]["effective_tokens"] = 3_600_000
            alerts5 = await hub.token_monitor.ingest_host_agents("WIN", [w_agent], now_epoch=t0 + 180)
            rule_ids5 = {a["rule_id"] for a in alerts5}
            assert "global_hourly" in rule_ids5, rule_ids5

            # REST endpoints: /api/tokens/summary & /api/tokens/test-alert
            st, _, tok_sum = await call("/api/tokens/summary")
            assert st == 200 and tok_sum["global"]["delta_effective_1h"] >= 1_600_000, tok_sum
            st, _, test_al = await call("/api/tokens/test-alert", "POST", {})
            assert st == 200 and test_al["ok"] is True and test_al["channel"] == "bark", test_al

            # 9. Silent ACK does not wake target
            ack_res = await mcp_call(
                "hub_send_message",
                {
                    "from_agent_id": w1,
                    "to_agent_id": m1,
                    "thread_id": thread_id,
                    "msg_type": "ACK",
                    "body_md": "收到已归档",
                    "expect_reply": False,
                },
            )
            assert ack_res["message"]["deliveries"][0]["state"] == "stored_no_wake"

            # 10. Global mutex lock & conflict detection
            lk1 = await mcp_call(
                "hub_lock",
                {
                    "action": "acquire",
                    "resource": r"ue:C:\Projects\DemoApp",
                    "owner_agent_id": w1,
                    "reason": "跑回归测试",
                },
            )
            assert lk1["ok"] is True

            lk2 = await mcp_call(
                "hub_lock",
                {
                    "action": "acquire",
                    "resource": r"ue:C:\Projects\DemoApp",
                    "owner_agent_id": m1,
                    "reason": "尝试抢占",
                },
            )
            assert lk2["ok"] is False and lk2["conflict"] is True

            # 11. Inbox & Markdown Export
            inbox = await mcp_call("hub_inbox", {"agent_id": w1})
            assert inbox["unread_count"] >= 1
            exp = await mcp_call("hub_export_markdown", {"task_id": task_id})
            assert "# [T99] 验证跨机 AI 自动协作" in exp["markdown"]

            # 12. Test Node.js mcp-bridge.mjs stdio <-> HTTP live against this test server!
            bridge_cmd = [
                "node",
                str(ROOT / "daemon" / "mcp-bridge.mjs"),
                "--url",
                f"{base}/ai/mcp",
            ]
            init_line = json.dumps({
                "jsonrpc": "2.0",
                "id": 7,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "clientInfo": {"name": "bridge-test", "version": "1.0"}},
            }) + "\n"
            list_line = json.dumps({"jsonrpc": "2.0", "id": 8, "method": "tools/list", "params": {}}) + "\n"
            proc = await loop.run_in_executor(
                None,
                lambda: subprocess.run(
                    bridge_cmd,
                    input=(init_line + list_line).encode("utf-8"),
                    capture_output=True,
                    timeout=10,
                ),
            )
            assert proc.returncode == 0, f"mcp-bridge failed: {proc.stderr.decode('utf-8', 'replace')}"
            bridge_lines = [json.loads(x) for x in proc.stdout.decode("utf-8").splitlines() if x.strip()]
            assert len(bridge_lines) == 2 and bridge_lines[0]["id"] == 7 and bridge_lines[1]["id"] == 8

            # 13. Test Node.js hub-cli.mjs status against test server
            cli_proc = await loop.run_in_executor(
                None,
                lambda: subprocess.run(
                    ["node", str(ROOT / "daemon" / "hub-cli.mjs"), "status", "--hub", base],
                    capture_output=True,
                    timeout=10,
                ),
            )
            assert cli_proc.returncode == 0 and "Win-客户端开发" in cli_proc.stdout.decode("utf-8")

            # 14. Test live host-daemon.mjs WebSocket handshake + real host_sync + token_usage
            daemon_proc = subprocess.Popen(
                [
                    "node",
                    str(ROOT / "daemon" / "host-daemon.mjs"),
                    "--hub",
                    base,
                    "--host",
                    "WIN",
                    "--interval",
                    "10000",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                synced = False
                for _ in range(25):
                    await asyncio.sleep(0.3)
                    snap = hub.get_snapshot()
                    win_host = next((h for h in snap["hosts"] if h["host_id"] == "WIN"), None)
                    if win_host and win_host["online"] and win_host["hostname"]:
                        synced = True
                        break
                assert synced, f"Windows host-daemon failed to sync over WS; hosts={hub.get_snapshot()['hosts']}"
                snap = hub.get_snapshot()
                win_agents = [a for a in snap["agents"] if a["host"] == "WIN" and a["source"] == "daemon"]
                with_tok = [a for a in win_agents if isinstance(a.get("meta"), dict) and a["meta"].get("token_usage")]
                print(
                    f"WS Daemon Sync OK: host={snap['hosts'][0]['hostname']}, "
                    f"discovered_win_agents={len(win_agents)}, with_token_usage={len(with_tok)}"
                )
            finally:
                daemon_proc.terminate()
                try:
                    daemon_proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    daemon_proc.kill()

            # 15. Multi-window token analytics (1h / 7d / all), 7-day retention, cache hit, rollups & timeseries
            dev_id = dev_reg["agent"]["id"]
            mac_id = mac_reg["agent"]["id"]
            now_ep = time.time()
            # Insert a 3-day-old sample (must be kept by 7-day retention, visible in 7d, excluded from 1h)
            db.record_token_sample(
                agent_id=dev_id,
                host="DEVBOX",
                tool="Codex",
                total_tokens=2_000_000,
                effective_tokens=200_000,
                output_tokens=50_000,
                delta_total=2_000_000,
                delta_effective=200_000,
                delta_output=50_000,
                rate_limit_used_pct=91.0,
                ts_epoch=now_ep - 3 * 86400,
            )
            # Insert fresh 1h deltas across two distinct machines & tools (note quota reset 91.0 -> 72.5)
            db.record_token_sample(
                agent_id=dev_id,
                host="DEVBOX",
                tool="Codex",
                total_tokens=4_000_000,
                effective_tokens=500_000,
                output_tokens=150_000,
                delta_total=2_000_000,
                delta_effective=300_000,
                delta_output=100_000,
                rate_limit_used_pct=72.5,
                ts_epoch=now_ep - 120,
            )
            db.record_token_sample(
                agent_id=mac_id,
                host="MAC",
                tool="Claude",
                total_tokens=1_000_000,
                effective_tokens=100_000,
                output_tokens=20_000,
                delta_total=1_000_000,
                delta_effective=100_000,
                delta_output=20_000,
                ts_epoch=now_ep - 60,
            )
            st, _, an_1h = await call("/api/tokens/analytics?range=1h", "GET")
            assert st == 200 and an_1h["range"] == "1h"
            assert an_1h["global"]["effective_tokens"] >= 400_000
            win_by_id = {w["agent_id"]: w for w in an_1h["windows"]}
            assert dev_id in win_by_id and mac_id in win_by_id
            # MAC Claude: 1,000,000 total, 100,000 effective, 20,000 output -> 80k uncached input, 900k cached -> 91.8% cache hit
            assert win_by_id[mac_id]["cached_tokens"] == 900_000
            assert win_by_id[mac_id]["cache_hit_pct"] == 91.8
            # Latest sample quota (72.5) must win over historical 91.0
            assert win_by_id[dev_id]["rate_limit_used_pct"] == 72.5
            assert any(h["key"] == "DEVBOX" for h in an_1h["by_host"])
            assert any(h["key"] == "MAC" for h in an_1h["by_host"])
            assert len(an_1h["timeseries"]) >= 10

            st, _, an_7d = await call("/api/tokens/analytics?range=7d", "GET")
            assert st == 200
            d1_7d = next(w for w in an_7d["windows"] if w["agent_id"] == dev_id)
            assert d1_7d["effective_tokens"] == 500_000, f"3-day sample should be retained in 7d: {d1_7d}"
            assert d1_7d["rate_limit_used_pct"] == 72.5

            st, _, an_all = await call("/api/tokens/analytics?range=all", "GET")
            assert st == 200 and an_all["global"]["total_tokens"] >= 5_000_000

            # 16. Custom pricing & CNY FX estimation
            st, _, updated_set = await call(
                "/api/settings",
                "PATCH",
                {
                    "token_monitor": {
                        "fx_cny": 7.5,
                        "daily_digest_enabled": True,
                        "daily_digest_hour": 0,
                        "pricing": {
                            "codex": {"uncached_input": 4.0, "cached_input": 0.5, "output": 20.0},
                        },
                    }
                },
            )
            assert st == 200 and updated_set["token_monitor"]["fx_cny"] == 7.5
            st, _, an_cost = await call("/api/tokens/analytics?range=1h", "GET")
            assert st == 200
            d1_cost = next(w for w in an_cost["windows"] if w["agent_id"] == dev_id)
            # 200k uncached * 4/1M (0.8) + 1.7M cached * 0.5/1M (0.85) + 100k output * 20/1M (2.0) = $3.65
            assert abs(d1_cost["est_usd"] - 3.65) < 0.01, f"Unexpected est_usd: {d1_cost}"
            assert abs(d1_cost["est_cny"] - d1_cost["est_usd"] * 7.5) < 0.01

            # 17. CSV Export (UTF-8 BOM + headers + data rows)
            def fetch_csv():
                with urllib.request.urlopen(f"{base}/api/tokens/export.csv?range=24h", timeout=5) as resp_csv:
                    return resp_csv.status, resp_csv.read()

            csv_status, raw_csv = await loop.run_in_executor(None, fetch_csv)
            assert csv_status == 200
            assert raw_csv.startswith(b"\xef\xbb\xbf"), "CSV must include UTF-8 BOM for Excel"
            text_csv = raw_csv.decode("utf-8-sig")
            assert "有效新增Token" in text_csv and "缓存命中率(%)" in text_csv
            assert "Linux-构建机" in text_csv

            # 18. Manual & scheduled daily Bark digest (with same-day dedup)
            sent_digests = []
            orig_notifier = hub.token_monitor.notifier

            async def fake_digest_notifier(tm_cfg, title, body, details):
                sent_digests.append((title, body, details))
                return True, "mock_bark", "OK"

            hub.token_monitor.notifier = fake_digest_notifier
            try:
                st, _, dig_res = await call("/api/tokens/send-digest", "POST", {})
                assert st == 200 and dig_res["ok"] is True
                assert "AIHUB 今日 Token 用量日报" in dig_res["title"]
                assert len(sent_digests) == 1

                # Scheduled check fires once today (daily_digest_hour=0), then deduplicates same day
                auto1 = await hub.token_monitor.maybe_send_daily_digest(now_epoch=now_ep)
                assert auto1 is not None and auto1["ok"] is True
                auto2 = await hub.token_monitor.maybe_send_daily_digest(now_epoch=now_ep + 120)
                assert auto2 is None, "Daily digest must not fire twice on the same date"
            finally:
                hub.token_monitor.notifier = orig_notifier

            # 19. Ghost-agent dedup: MCP hub_register without session_id or with short_code merges into daemon session
            daemon_codex = db.upsert_agent(
                {
                    "id": "mac-codex-01a27b3b-d9f",
                    "host": "MAC",
                    "tool": "Codex",
                    "alias": "原始守护会话",
                    "workdir": "~/projects/demo-app",
                    "session_id": "01a27b3b-d9fc-7422-a402-cb28fbb7563f",
                    "wake_mode": "codex_queue",
                    "source": "daemon",
                    "status": "running",
                }
            )
            dc_id = daemon_codex["id"]
            dc_code = daemon_codex["short_code"]
            # 19a. MCP registers with same host+tool+workdir and NO agent_id/session_id -> must merge, keep codex_queue
            r_merge = await mcp_call(
                "hub_register",
                {
                    "host": "MAC",
                    "tool": "Codex",
                    "alias": "跨机协作真任务名",
                    "workdir": "~/projects/demo-app",
                    "status": "running",
                    "summary": "已改名但保留唤醒能力",
                },
            )
            assert r_merge["agent"]["id"] == dc_id, f"Created ghost instead of merging: {r_merge}"
            assert r_merge["agent"]["short_code"] == dc_code
            assert r_merge["agent"]["session_id"] == "01a27b3b-d9fc-7422-a402-cb28fbb7563f"
            assert r_merge["agent"]["wake_mode"] == "codex_queue"
            assert r_merge["agent"]["source"] == "daemon"
            assert r_merge["agent"]["alias"] == "跨机协作真任务名"

            # 19b. MCP registers passing short_code as agent_id -> must resolve instead of creating id=short_code
            r_sc = await mcp_call(
                "hub_register",
                {
                    "agent_id": dc_code,
                    "host": "MAC",
                    "tool": "Codex",
                    "summary": "通过短号更新不建分身",
                },
            )
            assert r_sc["agent"]["id"] == dc_id, f"Short code created duplicate: {r_sc}"
            assert r_sc["agent"]["short_code"] == dc_code
            assert r_sc["agent"]["wake_mode"] == "codex_queue"

            # 20. Rate-limit alert regression: independent toggle, mixed fresh/stale batch dedup, stale snapshot skip
            iso = lambda ep: datetime.fromtimestamp(ep, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            rl_alerts_pushed = []
            orig_rl_notifier = hub.token_monitor.notifier

            async def fake_rl_notifier(tm_cfg, title, body, details):
                rl_alerts_pushed.append((title, body, details))
                return True, "bark", "Bark HTTP 200"

            hub.token_monitor.notifier = fake_rl_notifier
            try:
                t_rl = time.time() + 1000.0

                # 20a. rate_limit_enabled=False blocks rate_limit_* while keeping agent_spike active
                st, _, rl_set = await call(
                    "/api/settings",
                    "PATCH",
                    {"token_monitor": {"enabled": True, "rate_limit_enabled": False}},
                )
                assert st == 200 and rl_set["token_monitor"]["rate_limit_enabled"] is False, rl_set

                rl_off_ag = {
                    "id": "win-codex-rl-off",
                    "host": "WIN_RL_OFF",
                    "tool": "Codex",
                    "status": "running",
                    "meta": {
                        "updated_iso": iso(t_rl - 10),
                        "token_usage": {
                            "total_tokens": 1_000_000,
                            "effective_tokens": 100_000,
                            "output_tokens": 20_000,
                            "rate_limit_used_pct": 87.0,
                        },
                    },
                }
                assert await hub.token_monitor.ingest_host_agents("WIN_RL_OFF", [rl_off_ag], now_epoch=t_rl) == []
                rl_off_ag["meta"]["token_usage"]["total_tokens"] = 5_000_000
                rl_off_ag["meta"]["token_usage"]["effective_tokens"] = 500_000
                rl_off_ag["meta"]["token_usage"]["output_tokens"] = 80_000
                rl_off_ag["meta"]["updated_iso"] = iso(t_rl + 20)
                a_off = await hub.token_monitor.ingest_host_agents("WIN_RL_OFF", [rl_off_ag], now_epoch=t_rl + 30)
                off_rules = {a["rule_id"] for a in a_off}
                assert "agent_spike" in off_rules, f"agent_spike should still fire when rate_limit_enabled=False: {off_rules}"
                assert not any(r.startswith("rate_limit_") for r in off_rules), f"rate_limit should be suppressed: {off_rules}"

                # Re-enable rate_limit_enabled=True for Rule D dedup & staleness tests
                st, _, rl_set2 = await call(
                    "/api/settings",
                    "PATCH",
                    {"token_monitor": {"rate_limit_enabled": True}},
                )
                assert st == 200 and rl_set2["token_monitor"]["rate_limit_enabled"] is True, rl_set2

                # 20b. Same host_sync with fresh 0% + old 87% (both orderings) across multiple rounds -> never alerts
                fresh_zero = {
                    "id": "win-codex-fresh-0",
                    "host": "WIN_MIXED",
                    "tool": "Codex",
                    "status": "running",
                    "meta": {
                        "updated_iso": iso(t_rl + 35),
                        "token_usage": {"total_tokens": 500_000, "effective_tokens": 50_000, "output_tokens": 5_000, "rate_limit_used_pct": 0.0},
                    },
                }
                old_87 = {
                    "id": "win-codex-old-87",
                    "host": "WIN_MIXED",
                    "tool": "Codex",
                    "status": "idle",
                    "meta": {
                        "updated_iso": iso(t_rl - 22 * 3600),
                        "token_usage": {"total_tokens": 900_000, "effective_tokens": 90_000, "output_tokens": 9_000, "rate_limit_used_pct": 87.0},
                    },
                }
                for step_i in range(4):
                    batch = [fresh_zero, old_87] if step_i % 2 == 0 else [old_87, fresh_zero]
                    res = await hub.token_monitor.ingest_host_agents("WIN_MIXED", batch, now_epoch=t_rl + 40 + step_i * 8)
                    assert not any(a["rule_id"].startswith("rate_limit_") for a in res), f"Mixed 0%/87% false alert on round {step_i}: {res}"

                # 20c. Same host_sync with fresh 87% + older 0% -> alerts ONCE, older 0% must NOT clear cooldown
                fresh_87 = {
                    "id": "win-codex-fresh-87",
                    "host": "WIN_MIXED_HI",
                    "tool": "Codex",
                    "status": "running",
                    "meta": {
                        "updated_iso": iso(t_rl + 95),
                        "token_usage": {"total_tokens": 500_000, "effective_tokens": 50_000, "output_tokens": 5_000, "rate_limit_used_pct": 87.0},
                    },
                }
                older_zero = {
                    "id": "win-codex-older-0",
                    "host": "WIN_MIXED_HI",
                    "tool": "Codex",
                    "status": "idle",
                    "meta": {
                        "updated_iso": iso(t_rl - 7200),
                        "token_usage": {"total_tokens": 400_000, "effective_tokens": 40_000, "output_tokens": 4_000, "rate_limit_used_pct": 0.0},
                    },
                }
                r_hi_0 = await hub.token_monitor.ingest_host_agents("WIN_MIXED_HI", [older_zero, fresh_87], now_epoch=t_rl + 100)
                assert [a["rule_id"] for a in r_hi_0] == ["rate_limit_80"], r_hi_0
                r_hi_1 = await hub.token_monitor.ingest_host_agents("WIN_MIXED_HI", [older_zero, fresh_87], now_epoch=t_rl + 108)
                assert r_hi_1 == [], f"Older 0% session cleared cooldown and spammed: {r_hi_1}"
                r_hi_2 = await hub.token_monitor.ingest_host_agents("WIN_MIXED_HI", [fresh_87, older_zero], now_epoch=t_rl + 116)
                assert r_hi_2 == [], f"Cooldown failed on round 3: {r_hi_2}"

                # 20d. Single stale idle session (>1h old) with 89% -> must NOT trigger rate_limit_80
                stale_89 = {
                    "id": "mac-codex-stale-89",
                    "host": "MAC_STALE",
                    "tool": "Codex",
                    "status": "idle",
                    "meta": {
                        "updated_iso": iso(t_rl - 2 * 3600),
                        "token_usage": {"total_tokens": 800_000, "effective_tokens": 80_000, "output_tokens": 8_000, "rate_limit_used_pct": 89.0},
                    },
                }
                r_stale = await hub.token_monitor.ingest_host_agents("MAC_STALE", [stale_89], now_epoch=t_rl + 120)
                assert r_stale == [], f"Stale >1h session should not trigger rate_limit alert: {r_stale}"
            finally:
                hub.token_monitor.notifier = orig_rl_notifier

            print("ALL 20 END-TO-END TESTS PASSED!")
        finally:
            await srv.stop()
            db.close()


if __name__ == "__main__":
    asyncio.run(run_all_tests())
