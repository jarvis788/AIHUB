"""Core orchestration service: routing, guardrails, daemon dispatch, UI broadcast."""

from __future__ import annotations

import asyncio
import base64
import json
import ntpath
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from .config import HubConfig
from .db import HubDB, utc_now_iso
from .token_monitor import TokenMonitor
from .ws_proto import AsyncWebSocket, WebSocketClosed

SAFE_EXT_RE = re.compile(r"^[a-zA-Z0-9]{1,8}$")
MENTION_RE = re.compile(r"@([A-Za-z]\d+)\b")
CHAT_TICKET = re.compile(r"chat_[a-f0-9]{32}")


class HubService:
    """In-process state coordinator connecting DB, Web UI sockets, and Host Daemons."""

    def __init__(self, config: HubConfig, db: HubDB):
        self.config = config
        self.db = db
        self.token_monitor = TokenMonitor(db)
        self.config.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.ui_sockets: Set[AsyncWebSocket] = set()
        self.daemon_sockets: Dict[str, AsyncWebSocket] = {}
        self._bg_tasks: Set[asyncio.Task] = set()
        self._opening: Dict[str, asyncio.TimerHandle] = {}
        self.db.expire_interrupted_chats()

    # ---------- Snapshot & Broadcast ----------

    def get_snapshot(self) -> Dict[str, Any]:
        return {
            "server_time": utc_now_iso(),
            "app_title": self.config.app_title,
            "home_link": self.config.home_link,
            "host_labels": self.config.host_labels,
            "settings": self.db.get_settings(),
            "hosts": self.db.list_hosts(),
            "connected_daemons": sorted(self.daemon_sockets.keys()),
            "projects": self.db.list_projects(),
            "agents": self.db.list_agents(include_archived=False),
            "tasks": self.db.list_tasks(),
            "threads": self.db.list_threads(),
            "locks": self.db.list_locks(),
            "pending_approvals": self.db.list_pending_approvals(),
            "quick_links": self.config.quick_links,
            "token_summary": self.token_monitor.get_summary(),
        }

    async def broadcast_ui(self, event: str, data: Any) -> None:
        if not self.ui_sockets:
            return
        payload = json.dumps({"event": event, "data": data}, ensure_ascii=False)
        dead: List[AsyncWebSocket] = []
        for ws in list(self.ui_sockets):
            try:
                await ws.send_text(payload)
            except WebSocketClosed:
                dead.append(ws)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.ui_sockets.discard(ws)

    def schedule_broadcast(self, event: str, data: Any) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self.broadcast_ui(event, data))
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def send_to_daemon(self, host: str, payload: Dict[str, Any]) -> bool:
        ws = self.daemon_sockets.get(host.upper())
        if not ws or ws.closed:
            return False
        try:
            await ws.send_json(payload)
            return True
        except WebSocketClosed:
            self.daemon_sockets.pop(host.upper(), None)
            self.db.set_host_offline(host.upper())
            return False

    # ---------- Daemon Lifecycle & Sync ----------

    async def attach_daemon(self, host: str, ws: AsyncWebSocket, remote_ip: str = "") -> None:
        h = host.upper()
        old = self.daemon_sockets.get(h)
        if old and old is not ws:
            await old.close(1000, "Replaced by newer daemon connection")
        self.daemon_sockets[h] = ws
        self.db.upsert_host(host_id=h, ip=remote_ip, online=True)
        await self.broadcast_ui("hosts_updated", self.db.list_hosts())

    async def detach_daemon(self, host: str, ws: AsyncWebSocket) -> None:
        h = host.upper()
        if self.daemon_sockets.get(h) is ws:
            self.daemon_sockets.pop(h, None)
            self.db.set_host_offline(h)
            if h == "WIN":
                for ticket in list(self._opening):
                    await self._finish_chat({"ticket": ticket, "error": "Windows 已断开，未投递。"})
            await self.broadcast_ui("hosts_updated", self.db.list_hosts())

    async def handle_daemon_event(
        self, host: str, payload: Dict[str, Any], remote_ip: str = ""
    ) -> None:
        h = host.upper()
        etype = payload.get("type", "")

        if etype == "host_sync":
            self.db.upsert_host(
                host_id=h,
                os_name=payload.get("os_name", ""),
                ip=payload.get("ip") or remote_ip,
                hostname=payload.get("hostname", ""),
                online=True,
                metrics=payload.get("metrics") or {},
                repos=payload.get("repos") or [],
                ue_projects=payload.get("ue_projects") or [],
            )
            # Sync discovered UE / auto resource locks
            auto_locks = []
            for ue in payload.get("ue_projects") or []:
                uproj = ue.get("project_dir") or ue.get("uproject") or ""
                if uproj:
                    auto_locks.append(
                        {
                            "resource": f"ue:{uproj}",
                            "owner_agent_id": f"ue-{h.lower()}-{ue.get('pid', 0)}",
                            "owner_label": f"{h} UnrealEditor (PID {ue.get('pid', '?')})",
                            "reason": ue.get("title") or uproj,
                        }
                    )
            self.db.sync_auto_locks(h, auto_locks, ttl_seconds=60)

            active_ids: List[str] = []
            saved_agents: List[Dict[str, Any]] = []
            for ag in payload.get("agents") or []:
                ag_data = dict(ag)
                ag_data["host"] = h
                ag_data.setdefault("source", "daemon")
                saved = self.db.upsert_agent(ag_data)
                active_ids.append(saved["id"])
                saved_agents.append(saved)

            self.db.mark_missing_daemon_agents_offline(h, active_ids)
            fired_alerts = await self.token_monitor.ingest_host_agents(h, saved_agents)
            token_summary = self.token_monitor.get_summary()
            await self.broadcast_ui("state_sync", {
                "hosts": self.db.list_hosts(),
                "agents": self.db.list_agents(),
                "locks": self.db.list_locks(),
                "connected_daemons": sorted(self.daemon_sockets.keys()),
                "token_summary": token_summary,
            })
            for alert in fired_alerts:
                await self.broadcast_ui("token_alert", alert)

        elif etype == "new_chat_result" and h == "WIN":
            await self._finish_chat(payload)

        elif etype == "delivery_ack":
            did = payload.get("delivery_id", "")
            state = payload.get("state", "delivered")
            detail = payload.get("detail", "")
            if did:
                updated = self.db.update_delivery(did, state=state, detail=detail)
                if updated:
                    msg = self.db.get_message(updated["message_id"])
                    if msg:
                        await self.broadcast_ui("message_updated", msg)
                    await self.broadcast_ui("agents_updated", self.db.list_agents())

        elif etype == "terminal_chunk":
            agent_id = payload.get("agent_id", "")
            lines = payload.get("lines") or []
            stream = payload.get("stream", "stdout")
            if agent_id and lines:
                if isinstance(lines, str):
                    lines = lines.splitlines()
                self.db.append_terminal_lines(agent_id, lines, stream=stream)
                # Touch agent activity
                self.db.upsert_agent(
                    {
                        "id": agent_id,
                        "host": h,
                        "tool": payload.get("tool", "cli"),
                        "summary": lines[-1][:140] if lines else "",
                        "touch_activity": True,
                    }
                )
                await self.broadcast_ui(
                    "terminal_chunk",
                    {
                        "agent_id": agent_id,
                        "stream": stream,
                        "lines": lines,
                        "ts": utc_now_iso(),
                    },
                )

        elif etype == "agent_status":
            ag = payload.get("agent")
            if isinstance(ag, dict):
                ag["host"] = h
                saved = self.db.upsert_agent(ag)
                await self.broadcast_ui("agents_updated", self.db.list_agents())
                await self.broadcast_ui("agent_updated", saved)

    # ---------- Guardrails & Message Routing ----------

    async def new_chat(self, sender: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """Create an independent thread. Never infer the recipient from message text."""
        if not isinstance(sender, str) or not all(
            isinstance(data.get(k, ""), str) for k in ("project_id", "title", "msg_type", "body_md")
        ):
            raise ValueError("发送人、项目、标题、消息类型和正文须为文本")
        if (data.get("msg_type") or "TASK").upper() not in ("TASK", "CONSULT", "QUESTION", "CHAT", "APPROVAL"):
            raise ValueError("不支持的首信类型")
        attachments = data.get("attachments", [])
        if not isinstance(attachments, list) or any(
            not isinstance(a, dict) or not re.fullmatch(r"/uploads/[0-9a-f]{14}\.[a-z0-9]{1,8}", str(a.get("url")))
            or not (self.config.uploads_dir / a["url"].split("/")[-1]).is_file() for a in attachments
        ):
            raise ValueError("请先通过 Hub 上传有效附件")
        project_id = (data.get("project_id") or "").strip()
        project = self.db.get_project(project_id)
        if not project or not project.get("win_path"):
            raise ValueError("请选择已配置 Windows 目录的项目")
        if data.get("host", "WIN") != "WIN" or data.get("tool", "Antigravity") != "Antigravity":
            raise ValueError("新建聊天目前仅支持 Windows Antigravity")
        if any(data.get(k) for k in ("to_agent_id", "thread_id", "task_id")):
            raise ValueError("新聊天不接受旧窗口或旧线程编号")
        if sender != "human" and (sender.lower() in ("admin", "user", "human") or not self.db.find_agent_by_ref(sender)):
            raise ValueError("请先用 hub_register 登记发送窗口")
        title = " ".join((data.get("title") or "").split())
        if not title or len(title) > 60:
            raise ValueError("新聊天标题须为 1 到 60 个字符")
        if not (data.get("body_md") or "").strip() and not data.get("attachments"):
            raise ValueError("请填写首信正文或附上文件")
        if not self._chat_available():
            raise ValueError("Windows 离线或本机尚未启用 Anti 新聊天功能，未投递")
        if self._opening:
            raise ValueError("已有一个新聊天正在登记，请等它完成后再试")
        ticket = "chat_" + uuid.uuid4().hex
        self.db.ensure_thread(ticket, project_id=project_id, title=title, channel_type="new_chat")
        return await self.send_message(
            from_agent_id=sender, project_id=project_id, thread_id=ticket, new_chat_title=title,
            body_md=data.get("body_md") or "", msg_type=data.get("msg_type") or "TASK",
            attachments=data.get("attachments") or [], expect_reply=bool(data.get("expect_reply", True)),
        )

    def _chat_available(self) -> bool:
        win = self.db.get_host("WIN")
        return bool("WIN" in self.daemon_sockets and win.get("online") and win.get("metrics", {}).get("new_chat"))

    async def _start_chat(self, delivery: Dict[str, Any], msg: Dict[str, Any]) -> None:
        ticket = delivery["target_agent_id"]
        project = self.db.get_project(msg["project_id"])
        if self._opening or not project or not self._chat_available():
            self.db.update_delivery(delivery["id"], "failed", "Anti 正忙或未连接，未投递。请稍后重试。")
            return
        self.db.update_delivery(delivery["id"], "opening_chat", "等待新聊天登记。如 Anti 显示草稿，请核对项目并发送。")
        self._opening[ticket] = asyncio.get_running_loop().call_later(120, self._chat_timeout, ticket)
        sent = await self.send_to_daemon("WIN", {
            "type": "open_antigravity_chat", "ticket": ticket, "workdir": project["win_path"],
        })
        if not sent:
            await self._finish_chat({"ticket": ticket, "error": "Windows 连接中断，未投递。"})

    def _chat_timeout(self, ticket: str) -> None:
        task = asyncio.create_task(self._finish_chat({"ticket": ticket, "error": "等待新聊天登记超时，未投递。"}))
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _finish_chat(self, payload: Dict[str, Any]) -> None:
        ticket = str(payload.get("ticket", ""))
        timer = self._opening.pop(ticket, None)
        if timer is None:
            return  # Unknown, expired or already bound.
        timer.cancel()
        msg = self.db.list_messages(thread_id=ticket, limit=1)[0]
        dlv = msg["deliveries"][0]
        if dlv["state"] != "opening_chat" or msg["to_agent_id"] != ticket:
            return
        sid = str(payload.get("session_id") or "")
        workdir = str(payload.get("workdir") or "")
        expected = (self.db.get_project(msg["project_id"]) or {}).get("win_path", "")
        aid = "win-agy-" + sid[:12]
        existing = self.db.get_agent(aid)
        error = str(payload.get("error") or "")[:220]
        if not error and (not re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", sid)
                          or not expected or ntpath.normcase(workdir) != ntpath.normcase(expected)
                          or (existing and (existing["session_id"] != sid or existing["archived"]
                              or existing["host"] != "WIN" or existing["tool"] != "Antigravity"
                              or ntpath.normcase(existing["workdir"]) != ntpath.normcase(expected)
                              or existing["created_at"] < dlv["updated_at"]))):
            error = "会话身份或项目不匹配，未投递。"
        if error:
            self.db.update_delivery(dlv["id"], "failed", error)
        else:
            thread = self.db.get_thread(ticket)
            agent = self.db.upsert_agent({
                "id": aid, "host": "WIN", "tool": "Antigravity", "session_id": sid,
                "workdir": expected, "project_id": msg["project_id"], "alias": thread["title"],
                "source": "daemon", "status": "running", "wake_mode": "gui_notify",
            })
            self.db.bind_new_chat(msg["id"], ticket, agent)
            await self.broadcast_ui("agents_updated", self.db.list_agents())
        await self.broadcast_ui("message_updated", self.db.get_message(msg["id"]))

    async def inbox_agent(self, ref: str) -> Optional[Dict[str, Any]]:
        if not CHAT_TICKET.fullmatch(ref):
            return self.db.find_agent_by_ref(ref)
        # Anti can call the MCP tool before its first turn appears in the local index.
        for _ in range(20):
            if ref not in self._opening:
                break
            await asyncio.sleep(0.25)
        msgs = self.db.list_messages(thread_id=ref, limit=1)
        if not msgs or not msgs[0]["deliveries"]:
            raise ValueError("新聊天编号无效")
        dlv = msgs[0]["deliveries"][0]
        if dlv["state"] not in ("delivered", "read"):
            raise ValueError(dlv["detail"] or "新聊天尚未登记")
        return self.db.get_agent(dlv["target_agent_id"])

    def _detect_sensitive_hit(self, text: str, keywords: List[str]) -> str:
        low = text.lower()
        for kw in keywords:
            if kw.lower() in low:
                return kw
        return ""

    async def send_message(
        self,
        from_agent_id: str,
        body_md: str,
        to_agent_id: str = "",
        project_id: str = "",
        task_id: str = "",
        thread_id: str = "",
        msg_type: str = "CHAT",
        attachments: Optional[List[Dict[str, Any]]] = None,
        expect_reply: bool = True,
        from_label: str = "",
        new_chat_title: str = "",
    ) -> Dict[str, Any]:
        body_md = (body_md or "").strip()
        if not body_md and not attachments:
            raise ValueError("body_md or attachments is required")

        msg_type = (msg_type or "CHAT").upper()
        is_human = from_agent_id.lower() in ("human", "user", "admin")

        sender_agent = None if is_human else self.db.find_agent_by_ref(from_agent_id)
        if sender_agent:
            from_agent_id = sender_agent["id"]
            if not from_label:
                from_label = f"[{sender_agent['short_code']} · {sender_agent['host']}·{sender_agent['tool']}] {sender_agent['display_name']}"
        elif is_human:
            from_agent_id = "human"
            from_label = from_label or "人类总控"
        else:
            from_label = from_label or from_agent_id

        # Resolve target agent (explicit ref or @W1/@M1 mention in body)
        target_agent = self.db.find_agent_by_ref(to_agent_id) if to_agent_id else None
        if new_chat_title:
            target_agent = {"id": thread_id, "host": "WIN", "tool": "Antigravity", "short_code": "新聊天",
                            "display_name": new_chat_title, "auto_wake_enabled": True}
        elif not target_agent and not to_agent_id:
            m = MENTION_RE.search(body_md)
            if m:
                target_agent = self.db.find_agent_by_ref(m.group(1))

        # Infer project & thread
        if not project_id:
            if task_id:
                t = self.db.get_task(task_id)
                if t:
                    project_id = t["project_id"]
            if not project_id and thread_id:
                th = self.db.get_thread(thread_id)
                if th:
                    project_id = th["project_id"]
            if not project_id and target_agent:
                project_id = target_agent["project_id"]
            if not project_id and sender_agent:
                project_id = sender_agent["project_id"]
            project_id = project_id or "general"

        thread = self.db.ensure_thread(
            thread_id=thread_id, project_id=project_id, task_id=task_id
        )
        thread_id = thread["id"]
        if not task_id and thread["task_id"]:
            task_id = thread["task_id"]

        settings = self.db.get_settings()
        proj = self.db.get_project(project_id)
        effective_mode = settings["routing_mode"]
        if proj and proj.get("routing_mode") in ("auto", "review", "paused"):
            effective_mode = proj["routing_mode"]

        # Calculate chain hop count (human message resets counter to 0)
        hop_count = 0 if is_human else (thread["auto_hops"] + 1)

        # Evaluate guardrails
        approval_status = "not_required"
        approval_reason = ""
        delivery_state = "pending"
        delivery_detail = ""

        if target_agent:
            to_id = target_agent["id"]
            to_label = f"[{target_agent['short_code']} · {target_agent['host']}·{target_agent['tool']}] {target_agent['display_name']}"
        else:
            to_id = ""
            to_label = f"#{proj['name'] if proj else project_id} 频道"

        if not is_human:
            hit_kw = self._detect_sensitive_hit(new_chat_title + "\n" + body_md, settings["sensitive_keywords"])
            if msg_type == "APPROVAL":
                approval_status = "pending"
                approval_reason = "AI 主动发起审批请求，等待人类拍板"
            elif hit_kw:
                approval_status = "pending"
                approval_reason = f"命中敏感动作关键词「{hit_kw}」，已自动拦截待拍板"
            elif target_agent and effective_mode == "review":
                approval_status = "pending"
                approval_reason = "当前为人工审核放行模式，请确认后投递"
            elif target_agent and expect_reply and settings["max_auto_hops"] > 0 and hop_count > settings["max_auto_hops"]:
                approval_status = "pending"
                approval_reason = (
                    f"同线程连续自动互聊已达 {hop_count} 轮（上限 {settings['max_auto_hops']} 轮），"
                    "已熔断暂停以防死循环烧额度，请确认继续"
                )

        if approval_status == "pending":
            delivery_state = "awaiting_approval"
            delivery_detail = approval_reason
        elif target_agent:
            if not new_chat_title and not is_human and not expect_reply and msg_type in ("ACK", "NOTE", "STATUS"):
                delivery_state = "stored_no_wake"
                delivery_detail = "回执/状态消息仅落库展示，不唤醒对方 LLM"
            elif not is_human and effective_mode == "paused":
                delivery_state = "queued_paused"
                delivery_detail = "自动投递已暂停，等待手动唤醒或恢复直通"
            elif not target_agent["auto_wake_enabled"] and not is_human:
                delivery_state = "queued_paused"
                delivery_detail = "该目标窗口已关闭自动唤醒，仅留存于收件箱"
            else:
                delivery_state = "dispatching"
                delivery_detail = "正在推送到目标主机 Daemon"

        msg = self.db.create_message(
            thread_id=thread_id,
            project_id=project_id,
            task_id=task_id,
            from_agent_id=from_agent_id,
            from_label=from_label,
            to_agent_id=to_id,
            to_label=to_label,
            msg_type=msg_type,
            body_md=body_md,
            attachments=attachments or [],
            expect_reply=expect_reply,
            hop_count=hop_count,
            approval_status=approval_status,
            approval_reason=approval_reason,
        )

        # Mark sender needs_human if blocked for approval
        if approval_status == "pending" and sender_agent:
            self.db.patch_agent(sender_agent["id"], {"status": "needs_human"})

        if target_agent:
            dlv = self.db.create_delivery(
                message_id=msg["id"],
                target_agent_id=target_agent["id"],
                target_host=target_agent["host"],
                state=delivery_state,
                detail=delivery_detail,
            )
            if delivery_state == "dispatching" and new_chat_title:
                await self._start_chat(dlv, msg)
            elif delivery_state == "dispatching":
                await self._dispatch_delivery_to_daemon(dlv, msg, target_agent)
            msg = self.db.get_message(msg["id"])  # refresh with deliveries

        await self.broadcast_ui("message_created", msg)
        await self.broadcast_ui("threads_updated", self.db.list_threads())
        await self.broadcast_ui("agents_updated", self.db.list_agents())
        if approval_status == "pending":
            await self.broadcast_ui(
                "approvals_updated", self.db.list_pending_approvals()
            )
        return msg  # type: ignore

    async def _dispatch_delivery_to_daemon(
        self,
        delivery: Dict[str, Any],
        msg: Dict[str, Any],
        target_agent: Dict[str, Any],
    ) -> None:
        host = target_agent["host"].upper()
        sent = await self.send_to_daemon(
            host,
            {
                "type": "dispatch_delivery",
                "delivery_id": delivery["id"],
                "message": msg,
                "target_agent": target_agent,
            },
        )
        if not sent:
            self.db.update_delivery(
                delivery["id"],
                state="queued_offline",
                detail=f"{host} 主机 Daemon 当前离线，待上线后可在收件箱读取或重新唤醒",
            )

    async def approve_message(
        self, message_id: str, note: str = ""
    ) -> Optional[Dict[str, Any]]:
        msg = self.db.get_message(message_id)
        if not msg:
            return None
        self.db.update_message_approval(message_id, "approved", approved_by="human")
        # Reset thread auto_hops so the next burst has a fresh budget
        self.db.set_thread_hops(msg["thread_id"], 0)
        if msg["from_agent_id"] != "human":
            sender = self.db.get_agent(msg["from_agent_id"])
            if sender and sender["status"] == "needs_human":
                self.db.patch_agent(sender["id"], {"status": "running"})

        for dlv in self.db.get_deliveries_for_message(message_id):
            if dlv["state"] in ("awaiting_approval", "queued_paused", "queued_offline"):
                if CHAT_TICKET.fullmatch(dlv["target_agent_id"]) and dlv["target_agent_id"] == msg["thread_id"]:
                    await self._start_chat(dlv, msg)
                    continue
                target = self.db.get_agent(dlv["target_agent_id"])
                if target:
                    self.db.update_delivery(
                        dlv["id"], state="dispatching", detail="人类已批准放行，正在投递"
                    )
                    await self._dispatch_delivery_to_daemon(dlv, msg, target)

        if note.strip():
            await self.send_message(
                from_agent_id="human",
                to_agent_id=msg["to_agent_id"] or msg["from_agent_id"],
                thread_id=msg["thread_id"],
                project_id=msg["project_id"],
                task_id=msg["task_id"],
                msg_type="CHAT",
                body_md=f"✅ 批准附言：{note.strip()}",
                expect_reply=False,
            )

        refreshed = self.db.get_message(message_id)
        await self.broadcast_ui("message_updated", refreshed)
        await self.broadcast_ui("approvals_updated", self.db.list_pending_approvals())
        await self.broadcast_ui("agents_updated", self.db.list_agents())
        return refreshed

    async def reject_message(
        self, message_id: str, reason: str = ""
    ) -> Optional[Dict[str, Any]]:
        msg = self.db.get_message(message_id)
        if not msg:
            return None
        self.db.update_message_approval(message_id, "rejected", approved_by="human")
        for dlv in self.db.get_deliveries_for_message(message_id):
            if dlv["state"] in ("awaiting_approval", "queued_paused"):
                self.db.update_delivery(
                    dlv["id"],
                    state="rejected",
                    detail=reason.strip() or "已被人类驳回",
                )
        refreshed = self.db.get_message(message_id)
        await self.broadcast_ui("message_updated", refreshed)
        await self.broadcast_ui("approvals_updated", self.db.list_pending_approvals())

        # Notify sender in thread why it was rejected
        reply_body = f"❌ 人类已驳回该审批请求（{msg['id']}）。" + (
            f"原因：{reason.strip()}" if reason.strip() else "请停下等待进一步指示。"
        )
        await self.send_message(
            from_agent_id="human",
            to_agent_id=msg["from_agent_id"] if msg["from_agent_id"] != "human" else "",
            thread_id=msg["thread_id"],
            project_id=msg["project_id"],
            task_id=msg["task_id"],
            msg_type="STATUS",
            body_md=reply_body,
            expect_reply=False,
        )
        return refreshed

    async def wake_agent(self, agent_id: str, prompt: str = "") -> Dict[str, Any]:
        agent = self.db.find_agent_by_ref(agent_id)
        if not agent:
            return {"ok": False, "error": "Agent not found"}
        inbox = self.db.get_agent_inbox(agent["id"], include_read=False, limit=10)
        text = prompt.strip() or (
            f"你在 AIHUB 有 {len(inbox)} 条未读消息，请立即调用 hub_inbox 查看并处理。"
        )
        msg = await self.send_message(
            from_agent_id="human",
            to_agent_id=agent["id"],
            project_id=agent["project_id"],
            task_id=agent["current_task_id"],
            msg_type="CHAT",
            body_md=text,
            expect_reply=True,
        )
        return {"ok": True, "message": msg}

    async def send_terminal_input(self, agent_id: str, text: str) -> Dict[str, Any]:
        agent = self.db.find_agent_by_ref(agent_id)
        if not agent:
            return {"ok": False, "error": "Agent not found"}
        sent = await self.send_to_daemon(
            agent["host"],
            {
                "type": "terminal_input",
                "agent_id": agent["id"],
                "session_id": agent["session_id"],
                "tool": agent["tool"],
                "wake_mode": agent["wake_mode"],
                "text": text,
            },
        )
        if not sent:
            return {"ok": False, "error": f"{agent['host']} Daemon 未在线"}
        self.db.append_terminal_lines(agent["id"], [f"> {text}"], stream="stdin")
        await self.broadcast_ui(
            "terminal_chunk",
            {
                "agent_id": agent["id"],
                "stream": "stdin",
                "lines": [f"> {text}"],
                "ts": utc_now_iso(),
            },
        )
        return {"ok": True}

    async def spawn_managed_agent(
        self,
        host: str,
        tool: str,
        project_id: str,
        workdir: str,
        alias: str = "",
        initial_prompt: str = "",
        model: str = "",
    ) -> Dict[str, Any]:
        h = host.upper()
        sent = await self.send_to_daemon(
            h,
            {
                "type": "spawn_agent",
                "tool": tool,
                "project_id": project_id,
                "workdir": workdir,
                "alias": alias,
                "initial_prompt": initial_prompt,
                "model": model,
            },
        )
        if not sent:
            return {"ok": False, "error": f"{h} Daemon 当前未连接，无法远程拉起终端"}
        return {"ok": True, "detail": f"已向 {h} Daemon 发送拉起 {tool} 终端指令"}

    # ---------- Attachments ----------

    def save_upload_bytes(
        self, filename: str, raw_bytes: bytes, mime: str = ""
    ) -> Dict[str, Any]:
        if len(raw_bytes) > self.config.max_upload_bytes:
            raise ValueError(
                f"文件超过限制 ({self.config.max_upload_bytes // (1024*1024)} MB)"
            )
        orig_name = Path(filename or "upload.bin").name
        ext = Path(orig_name).suffix.lstrip(".").lower()
        if not ext or not SAFE_EXT_RE.match(ext):
            ext = "png" if "png" in mime else ("jpg" if "jpeg" in mime else "bin")
        stored_name = f"{uuid.uuid4().hex[:14]}.{ext}"
        dest = self.config.uploads_dir / stored_name
        dest.write_bytes(raw_bytes)
        is_image = ext in ("png", "jpg", "jpeg", "gif", "webp", "bmp", "svg")
        return {
            "id": stored_name,
            "name": orig_name,
            "url": f"/uploads/{stored_name}",
            "size": len(raw_bytes),
            "is_image": is_image,
            "mime": mime or (f"image/{ext}" if is_image else "application/octet-stream"),
            "created_at": utc_now_iso(),
        }

    def save_upload_base64(
        self, filename: str, content_base64: str, mime: str = ""
    ) -> Dict[str, Any]:
        b64 = content_base64.strip()
        if "," in b64 and b64.startswith("data:"):
            head, b64 = b64.split(",", 1)
            if not mime and ";" in head:
                mime = head[5:].split(";", 1)[0]
        raw = base64.b64decode(b64)
        return self.save_upload_bytes(filename, raw, mime=mime)

    # ---------- Markdown Archival Export ----------

    def export_task_markdown(self, task_id: str) -> Optional[str]:
        task = self.db.get_task(task_id)
        if not task:
            return None
        proj = self.db.get_project(task["project_id"])
        msgs = self.db.list_messages(thread_id=task["thread_id"], limit=500)
        lines = [
            f"# [{task['code']}] {task['title']}",
            "",
            f"- **项目**：{proj['name'] if proj else task['project_id']}",
            f"- **状态**：`{task['status']}`",
            f"- **负责人**：`{task['owner_agent_id'] or '未指定'}`",
            f"- **创建时间**：{task['created_at']}",
            f"- **最后更新**：{task['updated_at']}",
            "",
        ]
        if task["checklist"]:
            lines.append("## 检查项")
            lines.append("")
            for item in task["checklist"]:
                mark = "x" if item.get("done") else " "
                lines.append(f"- [{mark}] {item.get('text', '')}")
            lines.append("")
        if task["spec_md"]:
            lines.append("## 任务详情 / 任务书")
            lines.append("")
            lines.append(task["spec_md"])
            lines.append("")
        if task["result_md"]:
            lines.append("## 交付结果")
            lines.append("")
            lines.append(task["result_md"])
            lines.append("")
        if msgs:
            lines.append("## AI 协作对话记录")
            lines.append("")
            for m in msgs:
                lines.append(
                    f"### {m['created_at']} · {m['from_label']} → {m['to_label']} (`{m['msg_type']}`)"
                )
                lines.append("")
                lines.append(m["body_md"])
                for att in m.get("attachments") or []:
                    lines.append(f"- 附件：[{att.get('name', 'file')}]({att.get('url', '')})")
                lines.append("")
        return "\n".join(lines)
