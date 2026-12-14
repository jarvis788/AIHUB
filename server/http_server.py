"""Lightweight zero-dependency Asyncio HTTP/1.1 + WebSocket server for AIHUB."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import re
from http import HTTPStatus
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

from .config import HubConfig
from .hub_service import HubService
from .mcp_handler import MCPHandler
from .ws_proto import AsyncWebSocket, WebSocketClosed

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/svg+xml", ".svg")


class HubHTTPServer:
    def __init__(self, config: HubConfig, hub: HubService, mcp: MCPHandler):
        self.config = config
        self.hub = hub
        self.mcp = mcp
        self._server: Optional[asyncio.AbstractServer] = None
        self._ping_task: Optional[asyncio.Task] = None
        self._digest_task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_connection,
            host=self.config.host,
            port=self.config.port,
            limit=4 * 1024 * 1024,
        )
        self._ping_task = asyncio.create_task(self._ws_keepalive_loop())
        self._digest_task = asyncio.create_task(self._daily_digest_loop())

    async def stop(self) -> None:
        if self._ping_task:
            self._ping_task.cancel()
        if self._digest_task:
            self._digest_task.cancel()
        for ws in list(self.hub.ui_sockets):
            await ws.close(1001, "Server shutting down")
        for ws in list(self.hub.daemon_sockets.values()):
            await ws.close(1001, "Server shutting down")
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    async def _ws_keepalive_loop(self) -> None:
        while True:
            await asyncio.sleep(25)
            for ws in list(self.hub.ui_sockets):
                try:
                    await ws.send_ping()
                except Exception:
                    self.hub.ui_sockets.discard(ws)
            for host, ws in list(self.hub.daemon_sockets.items()):
                try:
                    await ws.send_ping()
                except Exception:
                    await self.hub.detach_daemon(host, ws)

    async def _daily_digest_loop(self) -> None:
        while True:
            await asyncio.sleep(60)
            try:
                res = await self.hub.token_monitor.maybe_send_daily_digest()
                if res and res.get("alert"):
                    await self.hub.broadcast_ui("token_alert", res["alert"])
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

    async def _read_http_request(
        self, reader: asyncio.StreamReader
    ) -> Optional[Tuple[str, str, str, Dict[str, str], bytes]]:
        try:
            raw_head = await asyncio.wait_for(
                reader.readuntil(b"\r\n\r\n"), timeout=15.0
            )
        except Exception:
            return None

        head_text = raw_head[:-4].decode("iso-8859-1", errors="replace")
        lines = head_text.split("\r\n")
        if not lines or len(lines[0].split(" ")) < 3:
            return None
        method, target, version = lines[0].split(" ", 2)
        headers: Dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        body = b""
        te = headers.get("transfer-encoding", "").lower()
        if "chunked" in te:
            buf = bytearray()
            while True:
                sz_line = await reader.readuntil(b"\r\n")
                sz = int(sz_line.split(b";", 1)[0].strip(), 16)
                if sz == 0:
                    await reader.readuntil(b"\r\n")
                    break
                if len(buf) + sz > self.config.max_upload_bytes + 1024 * 1024:
                    raise ValueError("Payload too large")
                buf.extend(await reader.readexactly(sz))
                await reader.readexactly(2)  # CRLF
            body = bytes(buf)
        elif "content-length" in headers:
            cl = int(headers["content-length"])
            if cl > self.config.max_upload_bytes + 2 * 1024 * 1024:
                raise ValueError("Payload too large")
            if cl > 0:
                body = await asyncio.wait_for(reader.readexactly(cl), timeout=60.0)
        return method.upper(), target, version, headers, body

    async def _send_http_response(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        body: bytes,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        try:
            phrase = HTTPStatus(status).phrase
        except ValueError:
            phrase = "OK"
        hdrs = {
            "Content-Length": str(len(body)),
            "Connection": "close",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "Content-Type, Authorization, X-Hub-Token, X-Hub-Agent-Id, X-Filename, Mcp-Session-Id",
            "Access-Control-Allow-Methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
        }
        if headers:
            hdrs.update(headers)
        lines = [f"HTTP/1.1 {status} {phrase}"]
        for k, v in hdrs.items():
            lines.append(f"{k}: {v}")
        raw = ("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1") + body
        writer.write(raw)
        await writer.drain()

    def _json_resp(
        self, data: Any, status: int = 200, extra_headers: Optional[Dict[str, str]] = None
    ) -> Tuple[int, Dict[str, str], bytes]:
        hdrs = {"Content-Type": "application/json; charset=utf-8"}
        if extra_headers:
            hdrs.update(extra_headers)
        return status, hdrs, json.dumps(data, ensure_ascii=False).encode("utf-8")

    def _check_auth(self, headers: Dict[str, str], query: Dict[str, list]) -> bool:
        if not self.config.api_token:
            return True
        tok = (
            headers.get("x-hub-token")
            or headers.get("authorization", "").removeprefix("Bearer ").strip()
            or (query.get("token", [""])[0])
        )
        return tok == self.config.api_token

    async def _handle_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername")
        remote_ip = peer[0] if isinstance(peer, tuple) and peer else ""
        upgraded = False
        try:
            req = await self._read_http_request(reader)
            if not req:
                return
            method, target, _version, headers, body = req
            parsed = urlparse(target)
            path = unquote(parsed.path)
            query = parse_qs(parsed.query)

            if method == "OPTIONS":
                await self._send_http_response(writer, 204, b"")
                return

            # WebSocket Upgrade
            if headers.get("upgrade", "").lower() == "websocket":
                if not self._check_auth(headers, query):
                    await self._send_http_response(writer, 401, b"Unauthorized")
                    return
                ws_key = headers.get("sec-websocket-key", "")
                if not ws_key:
                    await self._send_http_response(writer, 400, b"Missing WS key")
                    return
                accept = AsyncWebSocket.build_accept_key(ws_key)
                handshake = (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii")
                writer.write(handshake)
                await writer.drain()
                upgraded = True
                ws = AsyncWebSocket(reader, writer, remote=headers.get("x-real-ip") or remote_ip)
                await self._handle_ws(path, ws, headers.get("x-real-ip") or remote_ip)
                return

            status, resp_headers, resp_body = await self._route_http(
                method, path, query, headers, body, remote_ip
            )
            await self._send_http_response(writer, status, resp_body, resp_headers)
        except ValueError as exc:
            try:
                status, hdrs, b = self._json_resp({"error": str(exc)}, status=400)
                await self._send_http_response(writer, status, b, hdrs)
            except Exception:
                pass
        except Exception as exc:
            try:
                status, hdrs, b = self._json_resp(
                    {"error": f"Internal error: {exc}"}, status=500
                )
                await self._send_http_response(writer, status, b, hdrs)
            except Exception:
                pass
        finally:
            if not upgraded:
                try:
                    writer.close()
                except Exception:
                    pass

    async def _handle_ws(self, path: str, ws: AsyncWebSocket, remote_ip: str) -> None:
        if path == "/ws/ui":
            self.hub.ui_sockets.add(ws)
            try:
                await ws.send_json({"event": "snapshot", "data": self.hub.get_snapshot()})
                while True:
                    txt = await ws.recv_text()
                    if txt is None:
                        break
                    try:
                        cmd = json.loads(txt)
                    except Exception:
                        continue
                    if cmd.get("type") == "ping":
                        await ws.send_json({"event": "pong"})
            finally:
                self.hub.ui_sockets.discard(ws)
                await ws.close()
            return

        m = re.match(r"^/ws/daemon/([a-zA-Z0-9_-]+)$", path)
        if m:
            host = m.group(1).upper()
            await self.hub.attach_daemon(host, ws, remote_ip=remote_ip)
            try:
                await ws.send_json(
                    {
                        "type": "welcome",
                        "host": host,
                        "projects": self.hub.db.list_projects(),
                    }
                )
                while True:
                    txt = await ws.recv_text()
                    if txt is None:
                        break
                    try:
                        payload = json.loads(txt)
                    except Exception:
                        continue
                    await self.hub.handle_daemon_event(host, payload, remote_ip=remote_ip)
            finally:
                await self.hub.detach_daemon(host, ws)
                await ws.close()
            return

        await ws.close(1008, "Unknown WebSocket path")

    async def _route_http(
        self,
        method: str,
        path: str,
        query: Dict[str, list],
        headers: Dict[str, str],
        body: bytes,
        remote_ip: str,
    ) -> Tuple[int, Dict[str, str], bytes]:
        # Browser launches must originate on the Hub itself. Native MCP clients send no Origin.
        origin = headers.get("origin")
        if origin and method == "POST" and path == "/api/new-chat":
            if urlparse(origin).netloc.lower() != headers.get("host", "").lower() or origin == "null":
                return self._json_resp({"error": "请从 Hub 同源页面发起请求"}, status=403)

        # Health
        if path == "/api/health" and method == "GET":
            return self._json_resp(
                {
                    "ok": True,
                    "service": "aihub",
                    "daemons": sorted(self.hub.daemon_sockets.keys()),
                    "ui_clients": len(self.hub.ui_sockets),
                }
            )

        # MCP Streamable HTTP endpoint (MCP 2025-03-26 spec compliant)
        if path in ("/ai/mcp", "/mcp"):
            if not self._check_auth(headers, query):
                return self._json_resp({"error": "Unauthorized"}, status=401)
            if method == "POST":
                return await self.mcp.handle_http_post(body, headers)
            if method == "DELETE":
                return 200, {"Content-Type": "application/json"}, b'{"ok":true}'
            if method == "GET" and "text/event-stream" in headers.get("accept", "").lower():
                return (
                    405,
                    {"Allow": "POST, DELETE", "Content-Type": "application/json"},
                    b'{"error":"SSE stream not offered; use POST for Streamable HTTP"}',
                )
            return self._json_resp(
                {
                    "name": "aihub",
                    "transport": "streamable-http",
                    "endpoint": "/ai/mcp",
                    "hint": "Send MCP JSON-RPC 2.0 POST requests to /ai/mcp",
                }
            )

        # Uploaded attachments
        if path.startswith("/uploads/") and method == "GET":
            fname = Path(path.removeprefix("/uploads/")).name
            fpath = (self.config.uploads_dir / fname).resolve()
            if not str(fpath).startswith(str(self.config.uploads_dir.resolve())) or not fpath.is_file():
                return self._json_resp({"error": "Not found"}, status=404)
            mime, _ = mimetypes.guess_type(str(fpath))
            return (
                200,
                {
                    "Content-Type": mime or "application/octet-stream",
                    "Cache-Control": "public, max-age=86400",
                },
                fpath.read_bytes(),
            )

        # API routes
        if path.startswith("/api/"):
            if not self._check_auth(headers, query):
                return self._json_resp({"error": "Unauthorized"}, status=401)
            return await self._route_api(method, path, query, headers, body, remote_ip)

        # Static Cockpit UI
        if method == "GET":
            return self._serve_static(path)

        return self._json_resp({"error": "Not found"}, status=404)

    def _parse_json_body(self, body: bytes) -> Dict[str, Any]:
        if not body:
            return {}
        try:
            obj = json.loads(body.decode("utf-8"))
            if not isinstance(obj, dict):
                raise ValueError("JSON body must be an object")
            return obj
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON: {exc}") from exc

    async def _route_api(
        self,
        method: str,
        path: str,
        query: Dict[str, list],
        headers: Dict[str, str],
        body: bytes,
        remote_ip: str,
    ) -> Tuple[int, Dict[str, str], bytes]:
        db = self.hub.db

        if path == "/api/snapshot" and method == "GET":
            return self._json_resp(self.hub.get_snapshot())

        if path == "/api/settings":
            if method == "GET":
                return self._json_resp(db.get_settings())
            if method in ("POST", "PATCH", "PUT"):
                updated = db.update_settings(self._parse_json_body(body))
                await self.hub.broadcast_ui("settings_updated", updated)
                return self._json_resp(updated)

        # Token monitoring, analytics, CSV export & alerts
        if path == "/api/tokens/summary" and method == "GET":
            return self._json_resp(self.hub.token_monitor.get_summary())

        if path == "/api/tokens/analytics" and method == "GET":
            rng = query.get("range", ["1h"])[0]
            return self._json_resp(self.hub.token_monitor.get_analytics(range_key=rng))

        if path == "/api/tokens/export.csv" and method == "GET":
            rng = query.get("range", ["24h"])[0]
            fname, csv_bytes = self.hub.token_monitor.export_analytics_csv(range_key=rng)
            return (
                200,
                {
                    "Content-Type": "text/csv; charset=utf-8",
                    "Content-Disposition": f'attachment; filename="{fname}"',
                    "Cache-Control": "no-cache",
                },
                csv_bytes,
            )

        if path == "/api/tokens/test-alert" and method == "POST":
            res = await self.hub.token_monitor.send_test_alert()
            await self.hub.broadcast_ui("token_alert", res["alert"])
            return self._json_resp(res, status=200 if res.get("ok") else 400)

        if path == "/api/tokens/send-digest" and method == "POST":
            res = await self.hub.token_monitor.send_daily_digest(manual=True)
            await self.hub.broadcast_ui("token_alert", res["alert"])
            return self._json_resp(res, status=200 if res.get("ok") else 400)

        # Projects
        if path == "/api/projects":
            if method == "GET":
                return self._json_resp({"projects": db.list_projects()})
            if method == "POST":
                proj = db.upsert_project(self._parse_json_body(body))
                await self.hub.broadcast_ui("projects_updated", db.list_projects())
                await self.hub.broadcast_ui("threads_updated", db.list_threads())
                return self._json_resp(proj, status=201)

        # Agents
        if path == "/api/agents":
            if method == "GET":
                inc = query.get("include_archived", ["0"])[0] in ("1", "true", "yes")
                return self._json_resp({"agents": db.list_agents(include_archived=inc)})
            if method == "POST":
                ag = db.upsert_agent(self._parse_json_body(body))
                await self.hub.broadcast_ui("agents_updated", db.list_agents())
                return self._json_resp(ag, status=201)

        m = re.match(r"^/api/agents/([^/]+)$", path)
        if m:
            aid = m.group(1)
            if method == "GET":
                ag = db.find_agent_by_ref(aid)
                if not ag:
                    return self._json_resp({"error": "Agent not found"}, status=404)
                return self._json_resp(ag)
            if method in ("PATCH", "PUT"):
                ag = db.patch_agent(aid, self._parse_json_body(body))
                if not ag:
                    return self._json_resp({"error": "Agent not found"}, status=404)
                await self.hub.broadcast_ui("agents_updated", db.list_agents())
                return self._json_resp(ag)

        m = re.match(r"^/api/agents/([^/]+)/inbox$", path)
        if m and method == "GET":
            ag = db.find_agent_by_ref(m.group(1))
            if not ag:
                return self._json_resp({"error": "Agent not found"}, status=404)
            inc = query.get("include_read", ["0"])[0] in ("1", "true")
            return self._json_resp(
                {"items": db.get_agent_inbox(ag["id"], include_read=inc)}
            )

        m = re.match(r"^/api/agents/([^/]+)/wake$", path)
        if m and method == "POST":
            data = self._parse_json_body(body)
            res = await self.hub.wake_agent(m.group(1), prompt=data.get("prompt", ""))
            return self._json_resp(res, status=200 if res.get("ok") else 404)

        m = re.match(r"^/api/agents/([^/]+)/terminal$", path)
        if m:
            aid = m.group(1)
            if method == "GET":
                limit = int(query.get("limit", ["150"])[0])
                return self._json_resp({"logs": db.get_terminal_logs(aid, limit=limit)})
            if method == "POST":
                data = self._parse_json_body(body)
                text = (data.get("text") or "").strip()
                if not text:
                    raise ValueError("text is required")
                res = await self.hub.send_terminal_input(aid, text)
                return self._json_resp(res, status=200 if res.get("ok") else 400)

        # Spawn managed terminal on host
        m = re.match(r"^/api/hosts/([^/]+)/spawn$", path)
        if m and method == "POST":
            data = self._parse_json_body(body)
            res = await self.hub.spawn_managed_agent(
                host=m.group(1),
                tool=data.get("tool", "codex"),
                project_id=data.get("project_id", "general"),
                workdir=data.get("workdir", ""),
                alias=data.get("alias", ""),
                initial_prompt=data.get("initial_prompt", ""),
                model=data.get("model", ""),
            )
            return self._json_resp(res, status=200 if res.get("ok") else 400)

        # Tasks
        if path == "/api/tasks":
            if method == "GET":
                pid = query.get("project_id", [""])[0]
                return self._json_resp({"tasks": db.list_tasks(project_id=pid)})
            if method == "POST":
                task = db.upsert_task(self._parse_json_body(body))
                await self.hub.broadcast_ui("tasks_updated", db.list_tasks())
                await self.hub.broadcast_ui("threads_updated", db.list_threads())
                await self.hub.broadcast_ui("agents_updated", db.list_agents())
                return self._json_resp(task, status=201)

        m = re.match(r"^/api/tasks/([^/]+)$", path)
        if m:
            tid = m.group(1)
            if method == "GET":
                t = db.get_task(tid)
                if not t:
                    return self._json_resp({"error": "Task not found"}, status=404)
                return self._json_resp(t)
            if method in ("PATCH", "PUT"):
                data = self._parse_json_body(body)
                data["id"] = tid
                t = db.upsert_task(data)
                await self.hub.broadcast_ui("tasks_updated", db.list_tasks())
                await self.hub.broadcast_ui("threads_updated", db.list_threads())
                await self.hub.broadcast_ui("agents_updated", db.list_agents())
                return self._json_resp(t)

        m = re.match(r"^/api/tasks/([^/]+)/export$", path)
        if m and method == "GET":
            md = self.hub.export_task_markdown(m.group(1))
            if md is None:
                return self._json_resp({"error": "Task not found"}, status=404)
            return (
                200,
                {
                    "Content-Type": "text/markdown; charset=utf-8",
                    "Content-Disposition": f'attachment; filename="{m.group(1)}.md"',
                },
                md.encode("utf-8"),
            )

        # Threads & Messages
        if path == "/api/threads" and method == "GET":
            pid = query.get("project_id", [""])[0]
            return self._json_resp({"threads": db.list_threads(project_id=pid)})

        if path == "/api/new-chat" and method == "POST":
            if headers.get("content-type", "").split(";")[0].lower().strip() != "application/json":
                raise ValueError("新聊天只接受 JSON 请求")
            data = self._parse_json_body(body)
            msg = await self.hub.new_chat(data.get("from_agent_id") or "human", data)
            return self._json_resp(msg, status=202)

        if path == "/api/messages":
            if method == "GET":
                th = query.get("thread_id", [""])[0]
                pid = query.get("project_id", [""])[0]
                limit = int(query.get("limit", ["120"])[0])
                return self._json_resp(
                    {"messages": db.list_messages(thread_id=th, project_id=pid, limit=limit)}
                )
            if method == "POST":
                data = self._parse_json_body(body)
                msg = await self.hub.send_message(
                    from_agent_id=data.get("from_agent_id") or "human",
                    to_agent_id=data.get("to_agent_id") or "",
                    project_id=data.get("project_id") or "",
                    task_id=data.get("task_id") or "",
                    thread_id=data.get("thread_id") or "",
                    msg_type=data.get("msg_type") or "CHAT",
                    body_md=data.get("body_md") or "",
                    attachments=data.get("attachments") or [],
                    expect_reply=bool(data.get("expect_reply", True)),
                    from_label=data.get("from_label") or "",
                )
                return self._json_resp(msg, status=201)

        m = re.match(r"^/api/messages/([^/]+)/approve$", path)
        if m and method == "POST":
            data = self._parse_json_body(body)
            res = await self.hub.approve_message(m.group(1), note=data.get("note", ""))
            if not res:
                return self._json_resp({"error": "Message not found"}, status=404)
            return self._json_resp(res)

        m = re.match(r"^/api/messages/([^/]+)/reject$", path)
        if m and method == "POST":
            data = self._parse_json_body(body)
            res = await self.hub.reject_message(m.group(1), reason=data.get("reason", ""))
            if not res:
                return self._json_resp({"error": "Message not found"}, status=404)
            return self._json_resp(res)

        # Locks
        if path == "/api/locks":
            if method == "GET":
                return self._json_resp({"locks": db.list_locks()})
            if method == "POST":
                data = self._parse_json_body(body)
                res = db.acquire_lock(
                    resource=data.get("resource", ""),
                    owner_agent_id=data.get("owner_agent_id", "human"),
                    owner_label=data.get("owner_label", "人类手动加锁"),
                    host=data.get("host", "WIN"),
                    reason=data.get("reason", ""),
                    ttl_seconds=int(data.get("ttl_seconds", 300)),
                )
                await self.hub.broadcast_ui("locks_updated", db.list_locks())
                return self._json_resp(res, status=200 if res.get("ok") else 409)
            if method == "DELETE":
                res_name = query.get("resource", [""])[0]
                if not res_name:
                    data = self._parse_json_body(body)
                    res_name = data.get("resource", "")
                res = db.release_lock(resource=res_name, force=True)
                await self.hub.broadcast_ui("locks_updated", db.list_locks())
                return self._json_resp(res)

        # Uploads (supports raw binary + X-Filename OR JSON base64)
        if path == "/api/uploads" and method == "POST":
            ctype = headers.get("content-type", "").lower()
            if "application/json" in ctype:
                data = self._parse_json_body(body)
                att = self.hub.save_upload_base64(
                    filename=data.get("filename", "image.png"),
                    content_base64=data.get("content_base64", ""),
                    mime=data.get("mime", ""),
                )
                return self._json_resp(att, status=201)
            fname = unquote(headers.get("x-filename", "upload.png"))
            att = self.hub.save_upload_bytes(fname, body, mime=ctype.split(";", 1)[0])
            return self._json_resp(att, status=201)

        return self._json_resp({"error": f"Unknown API route: {method} {path}"}, status=404)

    def _serve_static(self, path: str) -> Tuple[int, Dict[str, str], bytes]:
        static_root = self.config.static_dir.resolve()
        rel = path.lstrip("/")
        if not rel or rel == "ai" or rel == "ai/":
            rel = "index.html"
        elif rel.startswith("ai/"):
            rel = rel.removeprefix("ai/")
        candidate = (static_root / rel).resolve()
        if not str(candidate).startswith(str(static_root)) or not candidate.is_file():
            candidate = static_root / "index.html"
        if not candidate.is_file():
            return 404, {"Content-Type": "text/plain"}, b"Static UI not found"
        mime, _ = mimetypes.guess_type(str(candidate))
        return (
            200,
            {
                "Content-Type": f"{mime or 'application/octet-stream'}; charset=utf-8"
                if (mime or "").startswith(("text/", "application/javascript"))
                else (mime or "application/octet-stream"),
                "Cache-Control": "no-cache",
            },
            candidate.read_bytes(),
        )
