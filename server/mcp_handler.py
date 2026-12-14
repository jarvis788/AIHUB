"""Native Streamable HTTP MCP (JSON-RPC 2.0) handler for AIHUB."""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from .hub_service import CHAT_TICKET, HubService

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")

MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "hub_register",
        "description": "向 AIHUB 报到/更新当前 AI 窗口身份（机器、AI工具、项目、目录、窗口标签、Session ID、状态和当前摘要）。开新窗口或切换任务时调用。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string", "description": "可选，已有 agent_id 则更新"},
                "host": {"type": "string", "description": "所在机器标识（如 WIN / MAC / MBA / LINUX / SERVER，支持任意自定义名称）"},
                "tool": {"type": "string", "description": "AI 类型，如 Antigravity / Codex / Claude / Gemini"},
                "model": {"type": "string", "description": "当前模型名"},
                "role": {"type": "string", "description": "分工角色，如 前端 / 后端 / 审阅 / 总控"},
                "alias": {"type": "string", "description": "便于一眼辨识的短名，如 Win-代码审阅"},
                "window_label": {"type": "string", "description": "窗口标题或终端标签名"},
                "workdir": {"type": "string", "description": "工作目录绝对路径"},
                "project_id": {"type": "string", "description": "所属项目 ID（可通过 hub_list_projects 查看）"},
                "session_id": {"type": "string", "description": "底层会话或线程 UUID（用于自动唤醒）"},
                "pid": {"type": "integer", "description": "进程 PID"},
                "wake_mode": {
                    "type": "string",
                    "enum": ["codex_queue", "claude_resume", "agy_resume", "managed_pty", "gui_notify"],
                    "description": "唤醒方式",
                },
                "status": {
                    "type": "string",
                    "enum": ["running", "idle", "needs_human", "offline"],
                    "description": "当前运行状态",
                },
                "summary": {"type": "string", "description": "一句话说明当前在做什么"},
                "current_task_id": {"type": "string", "description": "绑定的任务 ID"},
            },
            "required": ["host", "tool"],
        },
    },
    {
        "name": "hub_list_agents",
        "description": "查看已连接设备当前所有 AI 窗口、任务绑定、在线状态以及全局资源互斥锁（例如防止多窗口同时占用同一工程）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "可选，按项目过滤"},
                "include_archived": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "hub_list_projects",
        "description": "列出 AIHUB 上所有项目及其设备路径、活跃任务列表。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "hub_send_message",
        "description": "直接给另一个 AI 窗口（支持传 agent_id、短号如 W1/M1/B1 或别名）或项目频道发消息，取代手工文档传话与复制粘贴。支持敏感动作审批闸门及目标端唤醒投递。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_agent_id": {"type": "string", "description": "发送方 agent_id 或短号（如 W1 / M1）"},
                "to_agent_id": {"type": "string", "description": "目标 AI 的 agent_id / 短号（如 M1 / W2）或别名；留空则发到项目主频道"},
                "project_id": {"type": "string", "description": "所属项目 ID"},
                "task_id": {"type": "string", "description": "关联任务 ID"},
                "thread_id": {"type": "string", "description": "回复已有线程时传入 thread_id"},
                "msg_type": {
                    "type": "string",
                    "enum": ["TASK", "RESULT", "QUESTION", "CONSULT", "APPROVAL", "STATUS", "ACK", "CHAT"],
                    "default": "CHAT",
                    "description": "消息意图：TASK派单 / RESULT交稿 / QUESTION提问 / CONSULT请求会诊 / APPROVAL请求人类拍板 / STATUS状态同步 / ACK静默回执",
                },
                "body_md": {"type": "string", "description": "Markdown 正文内容"},
                "expect_reply": {
                    "type": "boolean",
                    "default": True,
                    "description": "是否期望对方回复；礼貌确认/纯归档请设为 false 避免无效唤醒",
                },
                "attachments": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "url": {"type": "string"},
                            "is_image": {"type": "boolean"},
                        },
                    },
                    "description": "已上传附件列表（先调用 hub_upload_attachment 获得 url）",
                },
            },
            "required": ["from_agent_id", "body_md"],
        },
    },
    {
        "name": "hub_new_chat",
        "description": "用户指定本机 Anti 新聊天时使用。请先上传附件。本机新会话和项目目录核对成功后才投递首信。返回的 opening_chat 表示等待登记，可用 hub_read_thread 查询进展。已有聊天用 hub_send_message。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "from_agent_id": {"type": "string", "description": "发送窗口的短号或 agent_id"},
                "project_id": {"type": "string", "description": "已配置 Windows 工作目录的项目"},
                "title": {"type": "string", "maxLength": 60, "description": "新聊天在 Hub 上显示的中文任务名"},
                "body_md": {"type": "string", "description": "首条消息"},
                "attachments": {"type": "array", "items": {"type": "object", "properties": {
                    "url": {"type": "string"}, "name": {"type": "string"}, "is_image": {"type": "boolean"}
                }, "required": ["url"]}},
                "expect_reply": {"type": "boolean", "default": True},
                "msg_type": {"type": "string", "enum": ["TASK", "CONSULT", "QUESTION", "CHAT", "APPROVAL"]},
            },
            "required": ["from_agent_id", "project_id", "title", "body_md"],
        },
    },
    {
        "name": "hub_inbox",
        "description": "拉取发给当前 AI 窗口的未读消息列表和投递详情。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string", "description": "当前窗口 agent_id 或短号（如 W1 / M1）"},
                "include_read": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 20},
            },
            "required": ["agent_id"],
        },
    },
    {
        "name": "hub_read_thread",
        "description": "读取指定线程（thread_id）或项目频道（project_id）的完整对话历史。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string"},
                "project_id": {"type": "string"},
                "limit": {"type": "integer", "default": 50},
            },
        },
    },
    {
        "name": "hub_ack_and_reply",
        "description": "将收到的某条消息标为已读，并可选地在同一线程回复发件人（若只需静默签收，可不传 reply_body 或设 expect_reply=false）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string", "description": "当前窗口 agent_id 或短号"},
                "message_id": {"type": "string", "description": "要签收的原始消息 ID"},
                "reply_body": {"type": "string", "description": "可选回复内容"},
                "msg_type": {
                    "type": "string",
                    "enum": ["RESULT", "CHAT", "QUESTION", "CONSULT", "APPROVAL", "ACK", "STATUS"],
                    "default": "CHAT",
                },
                "expect_reply": {"type": "boolean", "default": False},
                "attachments": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["agent_id", "message_id"],
        },
    },
    {
        "name": "hub_upsert_task",
        "description": "创建或更新任务详情（任务书、进度清单、交付结果、Git 提交状态），实时反映在 AIHUB 网页看板。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "已有任务 ID 则更新，省略则新建"},
                "project_id": {"type": "string"},
                "code": {"type": "string", "description": "短代号如 T29"},
                "title": {"type": "string"},
                "status": {
                    "type": "string",
                    "enum": ["todo", "in_progress", "review", "needs_human", "done", "blocked"],
                },
                "owner_agent_id": {"type": "string"},
                "spec_md": {"type": "string", "description": "任务书 Markdown"},
                "result_md": {"type": "string", "description": "交付结果 Markdown"},
                "checklist": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string"},
                            "done": {"type": "boolean"},
                        },
                    },
                },
                "git": {"type": "object", "description": "如 {branch, dirty_files, unpushed_commits}"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "hub_lock",
        "description": "全局资源互斥锁（防止多台电脑或多个 AI 同时占用同一个编辑器工程或独占 GPU 任务）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "acquire", "release"]},
                "resource": {"type": "string", "description": "锁名，例如 ue:C:\\Projects\\Demo 或 gpu:build"},
                "owner_agent_id": {"type": "string"},
                "host": {"type": "string"},
                "reason": {"type": "string"},
                "ttl_seconds": {"type": "integer", "default": 300},
            },
            "required": ["action"],
        },
    },
    {
        "name": "hub_upload_attachment",
        "description": "上传截图或日志附件（base64）到 AIHUB 附件存储，返回预览 URL，可直接附在消息里供各台电脑和手机查看。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "filename": {"type": "string", "description": "文件名，如 viewport-check.png"},
                "content_base64": {"type": "string", "description": "Base64 编码内容（可带或不带 data: 前缀）"},
                "mime": {"type": "string"},
            },
            "required": ["filename", "content_base64"],
        },
    },
    {
        "name": "hub_export_markdown",
        "description": "将某个任务及其全部 AI 协作对话导出为干净的 Markdown 归档文本，方便落盘到项目仓库 docs/。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
            },
            "required": ["task_id"],
        },
    },
]


class MCPHandler:
    """Implements MCP JSON-RPC 2.0 over Streamable HTTP."""

    def __init__(self, hub: HubService):
        self.hub = hub
        self.sessions: Dict[str, Dict[str, Any]] = {}

    async def handle_http_post(
        self, body: bytes, headers: Dict[str, str]
    ) -> Tuple[int, Dict[str, str], bytes]:
        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception as exc:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            return 400, {"Content-Type": "application/json"}, json.dumps(err).encode("utf-8")

        origin = headers.get("origin")
        if origin and (origin == "null" or urlparse(origin).netloc.lower() != headers.get("host", "").lower()):
            requests = payload if isinstance(payload, list) else [payload]
            if any(isinstance(item, dict) and isinstance(item.get("params"), dict)
                   and item["params"].get("name") == "hub_new_chat" for item in requests):
                return 403, {"Content-Type": "application/json"}, b'{"error":"Cross-origin new chat"}'
        default_agent_id = headers.get("x-hub-agent-id", "").strip()
        session_id = headers.get("mcp-session-id", "").strip()
        resp_headers: Dict[str, str] = {"Content-Type": "application/json"}

        if isinstance(payload, list):
            results = []
            for req in payload:
                r, new_sid = await self._dispatch_one(req, default_agent_id, session_id)
                if new_sid:
                    session_id = new_sid
                if r is not None:
                    results.append(r)
            if session_id:
                resp_headers["Mcp-Session-Id"] = session_id
            if not results:
                return 202, resp_headers, b""
            return 200, resp_headers, json.dumps(results, ensure_ascii=False).encode("utf-8")

        result, new_sid = await self._dispatch_one(payload, default_agent_id, session_id)
        if new_sid:
            resp_headers["Mcp-Session-Id"] = new_sid
        elif session_id:
            resp_headers["Mcp-Session-Id"] = session_id
        if result is None:
            return 202, resp_headers, b""
        return 200, resp_headers, json.dumps(result, ensure_ascii=False).encode("utf-8")

    async def _dispatch_one(
        self, req: Any, default_agent_id: str, session_id: str
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        if not isinstance(req, dict):
            return (
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Invalid Request"},
                },
                None,
            )

        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        # Notifications have no id
        if req_id is None and method.startswith("notifications/"):
            return None, None

        try:
            if method == "initialize":
                client_proto = params.get("protocolVersion", "2025-03-26")
                proto = (
                    client_proto
                    if client_proto in SUPPORTED_PROTOCOL_VERSIONS
                    else SUPPORTED_PROTOCOL_VERSIONS[0]
                )
                new_sid = session_id or f"mcp_{uuid.uuid4().hex[:12]}"
                self.sessions[new_sid] = {
                    "client_info": params.get("clientInfo", {}),
                    "default_agent_id": default_agent_id,
                }
                return (
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "protocolVersion": proto,
                            "capabilities": {"tools": {"listChanged": False}},
                            "serverInfo": {
                                "name": "aihub",
                                "version": "1.1.0",
                            },
                            "instructions": (
                                "这是多机多 AI 协作中枢（AIHUB）。"
                                "开新任务先用 hub_register 报到；用 hub_list_agents 查看在线窗口与全局互斥锁；"
                                "用户指定在 Windows 新建 Antigravity 对话时调用 hub_new_chat。"
                                "跨窗口沟通请调用 hub_send_message / hub_inbox / hub_ack_and_reply。"
                            ),
                        },
                    },
                    new_sid,
                )

            if method == "ping":
                return {"jsonrpc": "2.0", "id": req_id, "result": {}}, None

            if method == "tools/list":
                return (
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"tools": MCP_TOOLS},
                    },
                    None,
                )

            if method == "resources/list":
                return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}, None

            if method == "resources/templates/list":
                return {"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": []}}, None

            if method == "prompts/list":
                return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}, None

            if method == "tools/call":
                tool_name = params.get("name", "")
                args = params.get("arguments") or {}
                out = await self._call_tool(tool_name, args, default_agent_id)
                return (
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps(out, ensure_ascii=False, indent=2),
                                }
                            ],
                            "isError": False,
                        },
                    },
                    None,
                )

            return (
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                },
                None,
            )
        except Exception as exc:
            if method == "tools/call":
                return (
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": f"Error: {exc}"}],
                            "isError": True,
                        },
                    },
                    None,
                )
            return (
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": str(exc)},
                },
                None,
            )

    async def _call_tool(
        self, name: str, args: Dict[str, Any], default_agent_id: str
    ) -> Any:
        db = self.hub.db

        if name == "hub_register":
            data = dict(args)
            data.setdefault("source", "mcp")
            if default_agent_id and not data.get("agent_id") and not data.get("id"):
                data["id"] = default_agent_id
            agent = db.upsert_agent(data)
            await self.hub.broadcast_ui("agents_updated", db.list_agents())
            return {"ok": True, "agent": agent}

        if name == "hub_list_agents":
            agents = db.list_agents(include_archived=bool(args.get("include_archived", False)))
            pid = (args.get("project_id") or "").strip()
            if pid:
                agents = [a for a in agents if a["project_id"] == pid]
            return {
                "agents": agents,
                "locks": db.list_locks(),
                "hosts": db.list_hosts(),
                "settings": db.get_settings(),
            }

        if name == "hub_list_projects":
            return {
                "projects": db.list_projects(),
                "tasks": db.list_tasks(),
            }

        if name == "hub_new_chat":
            sender = (args.get("from_agent_id") or default_agent_id or "").strip()
            if not sender or sender.lower() in ("human", "admin", "user"):
                raise ValueError("新聊天需要有效的发送窗口短号")
            msg = await self.hub.new_chat(sender, args)
            return {"ok": True, "thread_id": msg["thread_id"], "message": msg,
                    "state": msg["deliveries"][0]["state"]}

        if name == "hub_send_message":
            from_id = (args.get("from_agent_id") or default_agent_id or "").strip()
            if not from_id:
                raise ValueError("from_agent_id is required")
            msg = await self.hub.send_message(
                from_agent_id=from_id,
                to_agent_id=(args.get("to_agent_id") or "").strip(),
                project_id=(args.get("project_id") or "").strip(),
                task_id=(args.get("task_id") or "").strip(),
                thread_id=(args.get("thread_id") or "").strip(),
                msg_type=(args.get("msg_type") or "CHAT").upper(),
                body_md=args.get("body_md") or "",
                attachments=args.get("attachments") or [],
                expect_reply=bool(args.get("expect_reply", True)),
            )
            return {"ok": True, "message": msg}

        if name == "hub_inbox":
            ref = (args.get("agent_id") or default_agent_id or "").strip()
            agent = await self.hub.inbox_agent(ref)
            if not agent:
                raise ValueError(f"Agent not found: {ref}")
            items = db.get_agent_inbox(
                agent["id"],
                include_read=bool(args.get("include_read", False)),
                limit=int(args.get("limit", 20)),
            )
            if CHAT_TICKET.fullmatch(ref):
                items = [item for item in items if item["message"]["thread_id"] == ref]
            return {
                "agent": {
                    "id": agent["id"],
                    "short_code": agent["short_code"],
                    "display_name": agent["display_name"],
                },
                "unread_count": len([x for x in items if not x["read_at"]]),
                "items": items,
            }

        if name == "hub_read_thread":
            th_id = (args.get("thread_id") or "").strip()
            pid = (args.get("project_id") or "").strip()
            limit = int(args.get("limit", 50))
            msgs = db.list_messages(thread_id=th_id, project_id=pid, limit=limit)
            return {"count": len(msgs), "messages": msgs}

        if name == "hub_ack_and_reply":
            ref = (args.get("agent_id") or default_agent_id or "").strip()
            agent = db.find_agent_by_ref(ref)
            if not agent:
                raise ValueError(f"Agent not found: {ref}")
            orig_id = (args.get("message_id") or "").strip()
            orig = db.get_message(orig_id)
            if not orig:
                raise ValueError(f"Message not found: {orig_id}")
            marked = db.mark_message_read(agent["id"], orig_id)
            reply_msg = None
            reply_body = (args.get("reply_body") or "").strip()
            if reply_body:
                target_back = (
                    orig["from_agent_id"]
                    if orig["from_agent_id"] != "human"
                    else ""
                )
                reply_msg = await self.hub.send_message(
                    from_agent_id=agent["id"],
                    to_agent_id=target_back,
                    thread_id=orig["thread_id"],
                    project_id=orig["project_id"],
                    task_id=orig["task_id"],
                    msg_type=(args.get("msg_type") or "CHAT").upper(),
                    body_md=reply_body,
                    attachments=args.get("attachments") or [],
                    expect_reply=bool(args.get("expect_reply", False)),
                )
            await self.hub.broadcast_ui("agents_updated", db.list_agents())
            return {"ok": True, "marked_read": marked, "reply_message": reply_msg}

        if name == "hub_upsert_task":
            task = db.upsert_task(args)
            await self.hub.broadcast_ui("tasks_updated", db.list_tasks())
            await self.hub.broadcast_ui("threads_updated", db.list_threads())
            await self.hub.broadcast_ui("agents_updated", db.list_agents())
            return {"ok": True, "task": task}

        if name == "hub_lock":
            action = (args.get("action") or "list").lower()
            if action == "list":
                return {"locks": db.list_locks()}
            resource = (args.get("resource") or "").strip()
            if not resource:
                raise ValueError("resource is required")
            owner_ref = (args.get("owner_agent_id") or default_agent_id or "").strip()
            owner_agent = db.find_agent_by_ref(owner_ref) if owner_ref else None
            owner_id = owner_agent["id"] if owner_agent else (owner_ref or "unknown")
            owner_label = (
                f"[{owner_agent['short_code']}] {owner_agent['display_name']}"
                if owner_agent
                else owner_id
            )
            host = (args.get("host") or (owner_agent["host"] if owner_agent else "")).upper()
            if action == "acquire":
                res = db.acquire_lock(
                    resource=resource,
                    owner_agent_id=owner_id,
                    owner_label=owner_label,
                    host=host,
                    reason=args.get("reason", ""),
                    ttl_seconds=int(args.get("ttl_seconds", 300)),
                    auto_detected=False,
                )
                await self.hub.broadcast_ui("locks_updated", db.list_locks())
                return res
            if action == "release":
                res = db.release_lock(resource=resource, owner_agent_id=owner_id)
                await self.hub.broadcast_ui("locks_updated", db.list_locks())
                return res
            raise ValueError(f"Unsupported lock action: {action}")

        if name == "hub_upload_attachment":
            att = self.hub.save_upload_base64(
                filename=args.get("filename", "image.png"),
                content_base64=args.get("content_base64", ""),
                mime=args.get("mime", ""),
            )
            return {"ok": True, "attachment": att}

        if name == "hub_export_markdown":
            tid = (args.get("task_id") or "").strip()
            md = self.hub.export_task_markdown(tid)
            if md is None:
                raise ValueError(f"Task not found: {tid}")
            return {"ok": True, "task_id": tid, "markdown": md}

        raise ValueError(f"Unknown tool: {name}")
