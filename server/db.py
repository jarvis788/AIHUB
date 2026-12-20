"""SQLite (WAL) persistence layer for AIHUB."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import (
    DEFAULT_MODEL_PRICING,
    DEFAULT_PROJECTS,
    DEFAULT_SENSITIVE_KEYWORDS,
    DEFAULT_TOKEN_MONITOR,
    HubConfig,
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _sanitize_pricing(
    raw_pricing: Any, fallback: Optional[Dict[str, Dict[str, float]]] = None
) -> Dict[str, Dict[str, float]]:
    base = {k: dict(v) for k, v in (fallback or DEFAULT_MODEL_PRICING).items()}
    if not isinstance(raw_pricing, dict):
        return base
    for k, v in raw_pricing.items():
        key = str(k or "").strip().lower()
        if not key or not isinstance(v, dict):
            continue
        cur = dict(base.get(key) or base.get("default") or DEFAULT_MODEL_PRICING["default"])
        for field in ("uncached_input", "cached_input", "output"):
            if field in v and v[field] is not None and v[field] != "":
                try:
                    cur[field] = round(max(0.0, min(500.0, float(v[field]))), 4)
                except (TypeError, ValueError):
                    pass
        base[key] = cur
    return base


def sanitize_token_monitor(
    raw: Any, defaults: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    base = dict(DEFAULT_TOKEN_MONITOR)
    base["pricing"] = _sanitize_pricing(DEFAULT_MODEL_PRICING)
    if defaults:
        for k, v in defaults.items():
            if k == "pricing":
                base["pricing"] = _sanitize_pricing(v, base["pricing"])
            else:
                base[k] = v
    if not isinstance(raw, dict):
        return base
    out = dict(base)
    out["pricing"] = _sanitize_pricing(raw.get("pricing"), base["pricing"])
    for bkey in ("enabled", "rate_limit_enabled", "daily_digest_enabled"):
        if bkey in raw:
            out[bkey] = bool(raw[bkey])
    for key in ("bark_url", "bark_group", "webhook_url", "public_url", "last_digest_date"):
        if key in raw and raw[key] is not None:
            out[key] = str(raw[key]).strip()
    int_bounds = {
        "window_minutes": (1, 60),
        "retention_days": (1, 30),
        "agent_effective_10m": (1_000, 100_000_000),
        "agent_total_10m": (10_000, 1_000_000_000),
        "unattended_effective_10m": (1_000, 100_000_000),
        "unattended_total_10m": (10_000, 1_000_000_000),
        "unattended_idle_minutes": (1, 240),
        "unattended_auto_hops": (1, 100),
        "global_effective_1h": (10_000, 1_000_000_000),
        "global_total_1h": (100_000, 10_000_000_000),
        "cooldown_minutes": (1, 1440),
        "daily_digest_hour": (0, 23),
    }
    for key, (lo, hi) in int_bounds.items():
        if key in raw and raw[key] is not None and raw[key] != "":
            try:
                out[key] = max(lo, min(hi, int(raw[key])))
            except (TypeError, ValueError):
                pass
    if "fx_cny" in raw and raw["fx_cny"] is not None and raw["fx_cny"] != "":
        try:
            out["fx_cny"] = round(max(0.1, min(100.0, float(raw["fx_cny"]))), 4)
        except (TypeError, ValueError):
            pass
    if "rate_limit_pcts" in raw and isinstance(raw["rate_limit_pcts"], list):
        pcts = []
        for x in raw["rate_limit_pcts"]:
            try:
                v = int(x)
                if 1 <= v <= 100:
                    pcts.append(v)
            except (TypeError, ValueError):
                pass
        if pcts:
            out["rate_limit_pcts"] = sorted(set(pcts))
    return out


class HubDB:
    """Thread-safe SQLite WAL repository for AIHUB state."""

    def __init__(self, db_path: Path, config: Optional[HubConfig] = None):
        self.db_path = Path(db_path)
        self.config = config
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            isolation_level=None,
        )
        self.conn.row_factory = sqlite3.Row
        self._init_schema()
        self._seed_defaults()

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def _exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            return self.conn.execute(sql, params)

    def _fetchall(self, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def _fetchone(self, sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self.conn.execute(sql, params).fetchone()
            return dict(row) if row is not None else None

    def _init_schema(self) -> None:
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL;")
            self.conn.execute("PRAGMA synchronous=NORMAL;")
            self.conn.execute("PRAGMA foreign_keys=ON;")
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS hosts (
                    host_id TEXT PRIMARY KEY,
                    os_name TEXT NOT NULL DEFAULT '',
                    ip TEXT NOT NULL DEFAULT '',
                    hostname TEXT NOT NULL DEFAULT '',
                    online INTEGER NOT NULL DEFAULT 0,
                    metrics_json TEXT NOT NULL DEFAULT '{}',
                    repos_json TEXT NOT NULL DEFAULT '[]',
                    ue_projects_json TEXT NOT NULL DEFAULT '[]',
                    last_seen TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    win_path TEXT NOT NULL DEFAULT '',
                    mac_path TEXT NOT NULL DEFAULT '',
                    match_keywords_json TEXT NOT NULL DEFAULT '[]',
                    color TEXT NOT NULL DEFAULT '#38bdf8',
                    routing_mode TEXT NOT NULL DEFAULT 'inherit',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS agents (
                    id TEXT PRIMARY KEY,
                    short_code TEXT NOT NULL DEFAULT '',
                    host TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    model TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL DEFAULT '',
                    alias TEXT NOT NULL DEFAULT '',
                    window_label TEXT NOT NULL DEFAULT '',
                    workdir TEXT NOT NULL DEFAULT '',
                    project_id TEXT NOT NULL DEFAULT 'general',
                    session_id TEXT NOT NULL DEFAULT '',
                    pid INTEGER,
                    wake_mode TEXT NOT NULL DEFAULT 'gui_notify',
                    source TEXT NOT NULL DEFAULT 'manual',
                    status TEXT NOT NULL DEFAULT 'idle',
                    summary TEXT NOT NULL DEFAULT '',
                    current_task_id TEXT NOT NULL DEFAULT '',
                    git_info_json TEXT NOT NULL DEFAULT '{}',
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    auto_wake_enabled INTEGER NOT NULL DEFAULT 1,
                    archived INTEGER NOT NULL DEFAULT 0,
                    last_activity_at TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL DEFAULT 'general',
                    code TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'todo',
                    priority TEXT NOT NULL DEFAULT 'normal',
                    owner_agent_id TEXT NOT NULL DEFAULT '',
                    spec_md TEXT NOT NULL DEFAULT '',
                    result_md TEXT NOT NULL DEFAULT '',
                    checklist_json TEXT NOT NULL DEFAULT '[]',
                    git_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS threads (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL DEFAULT 'general',
                    task_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    channel_type TEXT NOT NULL DEFAULT 'project',
                    participants_json TEXT NOT NULL DEFAULT '[]',
                    auto_hops INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    project_id TEXT NOT NULL DEFAULT 'general',
                    task_id TEXT NOT NULL DEFAULT '',
                    from_agent_id TEXT NOT NULL,
                    from_label TEXT NOT NULL DEFAULT '',
                    to_agent_id TEXT NOT NULL DEFAULT '',
                    to_label TEXT NOT NULL DEFAULT '',
                    msg_type TEXT NOT NULL DEFAULT 'CHAT',
                    body_md TEXT NOT NULL,
                    attachments_json TEXT NOT NULL DEFAULT '[]',
                    expect_reply INTEGER NOT NULL DEFAULT 1,
                    hop_count INTEGER NOT NULL DEFAULT 0,
                    approval_status TEXT NOT NULL DEFAULT 'not_required',
                    approval_reason TEXT NOT NULL DEFAULT '',
                    approved_by TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS deliveries (
                    id TEXT PRIMARY KEY,
                    message_id TEXT NOT NULL,
                    target_agent_id TEXT NOT NULL,
                    target_host TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL DEFAULT 'pending',
                    detail TEXT NOT NULL DEFAULT '',
                    read_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS locks (
                    resource TEXT PRIMARY KEY,
                    owner_agent_id TEXT NOT NULL,
                    owner_label TEXT NOT NULL DEFAULT '',
                    host TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    auto_detected INTEGER NOT NULL DEFAULT 0,
                    acquired_at TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS terminal_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    agent_id TEXT NOT NULL,
                    stream TEXT NOT NULL DEFAULT 'stdout',
                    line TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS token_samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    agent_id TEXT NOT NULL,
                    host TEXT NOT NULL DEFAULT '',
                    tool TEXT NOT NULL DEFAULT '',
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    effective_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    delta_total INTEGER NOT NULL DEFAULT 0,
                    delta_effective INTEGER NOT NULL DEFAULT 0,
                    delta_output INTEGER NOT NULL DEFAULT 0,
                    rate_limit_used_pct REAL,
                    ts_epoch REAL NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS token_alerts (
                    id TEXT PRIMARY KEY,
                    agent_id TEXT NOT NULL DEFAULT '',
                    host TEXT NOT NULL DEFAULT '',
                    rule_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    delta_effective INTEGER NOT NULL DEFAULT 0,
                    delta_total INTEGER NOT NULL DEFAULT 0,
                    channel TEXT NOT NULL DEFAULT '',
                    delivery_ok INTEGER NOT NULL DEFAULT 0,
                    delivery_detail TEXT NOT NULL DEFAULT '',
                    ts_epoch REAL NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_messages_project ON messages(project_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_deliveries_target ON deliveries(target_agent_id, state);
                CREATE INDEX IF NOT EXISTS idx_deliveries_msg ON deliveries(message_id);
                CREATE INDEX IF NOT EXISTS idx_terminal_agent ON terminal_logs(agent_id, id);
                CREATE INDEX IF NOT EXISTS idx_token_samples_ts ON token_samples(ts_epoch);
                CREATE INDEX IF NOT EXISTS idx_token_samples_agent ON token_samples(agent_id, ts_epoch);
                CREATE INDEX IF NOT EXISTS idx_token_alerts_ts ON token_alerts(ts_epoch);
                """
            )
            # Safe schema migration for existing installations
            cols = {
                r["name"]
                for r in self.conn.execute("PRAGMA table_info(projects)").fetchall()
            }
            if "match_keywords_json" not in cols:
                self.conn.execute(
                    "ALTER TABLE projects ADD COLUMN match_keywords_json TEXT NOT NULL DEFAULT '[]'"
                )

    def _seed_defaults(self) -> None:
        now = utc_now_iso()
        keywords = (
            self.config.sensitive_keywords
            if self.config
            else DEFAULT_SENSITIVE_KEYWORDS
        )
        projects = self.config.default_projects if self.config else DEFAULT_PROJECTS
        tm_defaults = sanitize_token_monitor(
            self.config.token_monitor_defaults if self.config else DEFAULT_TOKEN_MONITOR
        )
        defaults = {
            "routing_mode": "auto",  # auto | review | paused
            "max_auto_hops": "0",  # 0 = unlimited (direct pass-through)
            "sensitive_keywords": json.dumps(keywords, ensure_ascii=False),
            "stuck_alert_minutes": "15",
            "token_monitor": json.dumps(tm_defaults, ensure_ascii=False),
        }
        with self._lock:
            for k, v in defaults.items():
                self.conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value, updated_at) VALUES (?, ?, ?)",
                    (k, v, now),
                )
            # Gently backfill empty bark_url/webhook_url/public_url from external config
            if self.config:
                row = self.conn.execute(
                    "SELECT value FROM settings WHERE key = 'token_monitor'"
                ).fetchone()
                if row:
                    try:
                        existing_tm = json.loads(row["value"])
                    except Exception:
                        existing_tm = {}
                    changed = False
                    for fld in ("bark_url", "webhook_url", "public_url"):
                        if not existing_tm.get(fld) and tm_defaults.get(fld):
                            existing_tm[fld] = tm_defaults[fld]
                            changed = True
                    if changed:
                        merged = sanitize_token_monitor(existing_tm, tm_defaults)
                        self.conn.execute(
                            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES ('token_monitor', ?, ?)",
                            (json.dumps(merged, ensure_ascii=False), now),
                        )
            for p in projects:
                kws_json = json.dumps(p.get("match_keywords") or [], ensure_ascii=False)
                self.conn.execute(
                    """
                    INSERT OR IGNORE INTO projects(id, name, description, win_path, mac_path, match_keywords_json, color, routing_mode, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'inherit', ?)
                    """,
                    (
                        p["id"],
                        p["name"],
                        p.get("description", ""),
                        p.get("win_path", ""),
                        p.get("mac_path", ""),
                        kws_json,
                        p.get("color", "#38bdf8"),
                        now,
                    ),
                )
                if p.get("match_keywords"):
                    self.conn.execute(
                        "UPDATE projects SET match_keywords_json = ? WHERE id = ? AND match_keywords_json = '[]'",
                        (kws_json, p["id"]),
                    )
                # Ensure each project has a default main channel thread
                ch_id = f"ch_{p['id']}"
                self.conn.execute(
                    """
                    INSERT OR IGNORE INTO threads(id, project_id, task_id, title, channel_type, participants_json, auto_hops, created_at, updated_at)
                    VALUES (?, ?, '', ?, 'project', '[]', 0, ?, ?)
                    """,
                    (ch_id, p["id"], f"# {p['name']} 主频道", now, now),
                )

    # ---------- Settings ----------

    def get_settings(self) -> Dict[str, Any]:
        rows = self._fetchall("SELECT key, value FROM settings")
        raw = {r["key"]: r["value"] for r in rows}
        try:
            keywords = json.loads(raw.get("sensitive_keywords", "[]"))
        except json.JSONDecodeError:
            keywords = list(DEFAULT_SENSITIVE_KEYWORDS)
        try:
            raw_tm = json.loads(raw.get("token_monitor", "{}"))
        except json.JSONDecodeError:
            raw_tm = {}
        tm_defaults = (
            self.config.token_monitor_defaults if self.config else DEFAULT_TOKEN_MONITOR
        )
        return {
            "routing_mode": raw.get("routing_mode", "auto"),
            "max_auto_hops": int(raw.get("max_auto_hops", "0")),
            "sensitive_keywords": keywords,
            "stuck_alert_minutes": int(raw.get("stuck_alert_minutes", "15")),
            "token_monitor": sanitize_token_monitor(raw_tm, tm_defaults),
        }

    def update_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            if "routing_mode" in patch and patch["routing_mode"] in (
                "auto",
                "review",
                "paused",
            ):
                self.conn.execute(
                    "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES ('routing_mode', ?, ?)",
                    (patch["routing_mode"], now),
                )
            if "max_auto_hops" in patch:
                hops = max(0, min(99, int(patch["max_auto_hops"])))
                self.conn.execute(
                    "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES ('max_auto_hops', ?, ?)",
                    (str(hops), now),
                )
            if "stuck_alert_minutes" in patch:
                mins = max(1, min(240, int(patch["stuck_alert_minutes"])))
                self.conn.execute(
                    "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES ('stuck_alert_minutes', ?, ?)",
                    (str(mins), now),
                )
            if "sensitive_keywords" in patch and isinstance(
                patch["sensitive_keywords"], list
            ):
                cleaned = [str(x).strip() for x in patch["sensitive_keywords"] if str(x).strip()]
                self.conn.execute(
                    "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES ('sensitive_keywords', ?, ?)",
                    (json.dumps(cleaned, ensure_ascii=False), now),
                )
            if "token_monitor" in patch and isinstance(patch["token_monitor"], dict):
                current_tm = self.get_settings()["token_monitor"]
                merged = sanitize_token_monitor(
                    {**current_tm, **patch["token_monitor"]},
                    self.config.token_monitor_defaults if self.config else DEFAULT_TOKEN_MONITOR,
                )
                self.conn.execute(
                    "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES ('token_monitor', ?, ?)",
                    (json.dumps(merged, ensure_ascii=False), now),
                )
        return self.get_settings()

    # ---------- Hosts ----------

    def upsert_host(
        self,
        host_id: str,
        os_name: str = "",
        ip: str = "",
        hostname: str = "",
        online: bool = True,
        metrics: Optional[Dict[str, Any]] = None,
        repos: Optional[List[Dict[str, Any]]] = None,
        ue_projects: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        now = utc_now_iso()
        hid = host_id.upper()
        existing = self._fetchone("SELECT * FROM hosts WHERE host_id = ?", (hid,))
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO hosts(host_id, os_name, ip, hostname, online, metrics_json, repos_json, ue_projects_json, last_seen)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(host_id) DO UPDATE SET
                    os_name = CASE WHEN excluded.os_name != '' THEN excluded.os_name ELSE hosts.os_name END,
                    ip = CASE WHEN excluded.ip != '' THEN excluded.ip ELSE hosts.ip END,
                    hostname = CASE WHEN excluded.hostname != '' THEN excluded.hostname ELSE hosts.hostname END,
                    online = excluded.online,
                    metrics_json = excluded.metrics_json,
                    repos_json = excluded.repos_json,
                    ue_projects_json = excluded.ue_projects_json,
                    last_seen = excluded.last_seen
                """,
                (
                    hid,
                    os_name or (existing["os_name"] if existing else ""),
                    ip or (existing["ip"] if existing else ""),
                    hostname or (existing["hostname"] if existing else ""),
                    1 if online else 0,
                    json.dumps(metrics or {}, ensure_ascii=False),
                    json.dumps(repos or [], ensure_ascii=False),
                    json.dumps(ue_projects or [], ensure_ascii=False),
                    now,
                ),
            )
        return self.get_host(hid)

    def set_host_offline(self, host_id: str) -> None:
        self._exec(
            "UPDATE hosts SET online = 0, last_seen = ? WHERE host_id = ?",
            (utc_now_iso(), host_id.upper()),
        )

    def get_host(self, host_id: str) -> Dict[str, Any]:
        row = self._fetchone("SELECT * FROM hosts WHERE host_id = ?", (host_id.upper(),))
        if not row:
            return {}
        return self._hydrate_host(row)

    def list_hosts(self) -> List[Dict[str, Any]]:
        rows = self._fetchall("SELECT * FROM hosts ORDER BY host_id")
        return [self._hydrate_host(r) for r in rows]

    @staticmethod
    def _hydrate_host(row: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "host_id": row["host_id"],
            "os_name": row["os_name"],
            "ip": row["ip"],
            "hostname": row["hostname"],
            "online": bool(row["online"]),
            "metrics": json.loads(row.get("metrics_json") or "{}"),
            "repos": json.loads(row.get("repos_json") or "[]"),
            "ue_projects": json.loads(row.get("ue_projects_json") or "[]"),
            "last_seen": row["last_seen"],
        }

    # ---------- Projects ----------

    @staticmethod
    def _hydrate_project(row: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(row)
        raw_kws = out.pop("match_keywords_json", "[]")
        try:
            out["match_keywords"] = json.loads(raw_kws or "[]")
        except Exception:
            out["match_keywords"] = []
        return out

    def list_projects(self) -> List[Dict[str, Any]]:
        rows = self._fetchall("SELECT * FROM projects ORDER BY created_at, id")
        return [self._hydrate_project(r) for r in rows]

    def get_project(self, project_id: str) -> Optional[Dict[str, Any]]:
        row = self._fetchone("SELECT * FROM projects WHERE id = ?", (project_id,))
        return self._hydrate_project(row) if row else None

    def upsert_project(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        pid = (data.get("id") or new_id("proj")).strip().lower().replace(" ", "-")
        name = (data.get("name") or pid).strip()
        kws = data.get("match_keywords")
        kws_list = (
            [str(x).strip() for x in kws if str(x).strip()]
            if isinstance(kws, list)
            else []
        )
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO projects(id, name, description, win_path, mac_path, match_keywords_json, color, routing_mode, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    description = excluded.description,
                    win_path = excluded.win_path,
                    mac_path = excluded.mac_path,
                    match_keywords_json = excluded.match_keywords_json,
                    color = excluded.color,
                    routing_mode = excluded.routing_mode
                """,
                (
                    pid,
                    name,
                    data.get("description", ""),
                    data.get("win_path", ""),
                    data.get("mac_path", ""),
                    json.dumps(kws_list, ensure_ascii=False),
                    data.get("color", "#38bdf8"),
                    data.get("routing_mode", "inherit"),
                    now,
                ),
            )
            self.conn.execute(
                """
                INSERT OR IGNORE INTO threads(id, project_id, task_id, title, channel_type, participants_json, auto_hops, created_at, updated_at)
                VALUES (?, ?, '', ?, 'project', '[]', 0, ?, ?)
                """,
                (f"ch_{pid}", pid, f"# {name} 主频道", now, now),
            )
        return self.get_project(pid)  # type: ignore

    def infer_project_id(self, workdir: str) -> str:
        if not workdir:
            return "general"
        norm = workdir.replace("/", "\\").lower().rstrip("\\")
        # Longest match wins against configured project paths and match_keywords
        best_id = "general"
        best_score = 0
        for p in self.list_projects():
            if p["id"] == "general":
                continue
            for path_field in (p.get("win_path", ""), p.get("mac_path", "")):
                if not path_field:
                    continue
                cand = path_field.replace("/", "\\").lower().rstrip("\\")
                cand_tail = cand.lstrip("~\\")
                if norm == cand or norm.startswith(cand + "\\") or (cand_tail and cand_tail in norm):
                    score = len(cand) + 100
                    if score > best_score:
                        best_score = score
                        best_id = p["id"]
            for kw in p.get("match_keywords") or []:
                k = str(kw).replace("/", "\\").lower().strip()
                if k and k in norm:
                    score = len(k)
                    if score > best_score:
                        best_score = score
                        best_id = p["id"]
        return best_id

    # ---------- Agents ----------

    def _next_short_code(self, host: str) -> str:
        h = (host or "A").strip().upper()
        known = {"WIN": "W", "MAC": "M", "MBA": "B", "LINUX": "L", "SERVER": "S"}
        prefix = known.get(h)
        if not prefix:
            alpha = next((ch for ch in h if ch.isalpha() and ch.isascii()), "")
            prefix = alpha or "A"
        rows = self._fetchall(
            "SELECT short_code FROM agents WHERE short_code LIKE ?", (f"{prefix}%",)
        )
        max_num = 0
        for r in rows:
            sc = r["short_code"]
            if sc.startswith(prefix) and sc[len(prefix) :].isdigit():
                max_num = max(max_num, int(sc[len(prefix) :]))
        return f"{prefix}{max_num + 1}"

    def upsert_agent(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        host = (data.get("host") or "WIN").upper()
        tool = (data.get("tool") or "custom").strip()
        workdir = (data.get("workdir") or "").strip()
        project_id = (data.get("project_id") or "").strip() or self.infer_project_id(workdir)
        if not self.get_project(project_id):
            project_id = "general"

        agent_id = (data.get("id") or data.get("agent_id") or "").strip()
        sid = (data.get("session_id") or "").strip()
        src_hint = (data.get("source") or "mcp").strip().lower()

        def _norm_dir(p: str) -> str:
            return p.replace("\\", "/").rstrip("/").lower()

        if agent_id:
            # Resolve short code (e.g. "W36") to its real agent_id instead of creating a duplicate
            direct = self._fetchone("SELECT id FROM agents WHERE id = ?", (agent_id,))
            if not direct:
                resolved = self.find_agent_by_ref(agent_id)
                if resolved and (not data.get("host") or resolved["host"].upper() == host):
                    agent_id = resolved["id"]

        if not agent_id:
            # 1) Reuse existing agent with same host+tool+session_id if present
            if sid:
                found = self._fetchone(
                    "SELECT id FROM agents WHERE host = ? AND LOWER(tool) = LOWER(?) AND session_id = ? AND archived = 0",
                    (host, tool, sid),
                )
                if found:
                    agent_id = found["id"]
            # 2) When an MCP agent registers without agent_id/session_id, link to the matching
            #    live daemon-discovered session on the same host+tool so we preserve session_id & codex_queue
            if not agent_id and not sid and src_hint != "daemon":
                cands = self._fetchall(
                    """
                    SELECT id, workdir, project_id, session_id
                    FROM agents
                    WHERE host = ? AND LOWER(tool) = LOWER(?) AND source = 'daemon'
                      AND archived = 0 AND session_id != '' AND status IN ('running', 'idle')
                    ORDER BY last_activity_at DESC, last_seen DESC
                    LIMIT 20
                    """,
                    (host, tool),
                )
                if cands:
                    nw = _norm_dir(workdir)
                    matched = None
                    if nw:
                        matched = next((c for c in cands if _norm_dir(c.get("workdir") or "") == nw), None)
                    if not matched and project_id != "general":
                        matched = next((c for c in cands if (c.get("project_id") or "") == project_id), None)
                    if not matched and len(cands) == 1:
                        matched = cands[0]
                    if matched:
                        agent_id = matched["id"]
            if not agent_id:
                agent_id = new_id(f"{host.lower()}-{tool.lower().replace(' ', '')[:8]}")

        existing = self._fetchone("SELECT * FROM agents WHERE id = ?", (agent_id,))
        short_code = (
            (data.get("short_code") or "").strip()
            or (existing["short_code"] if existing and existing["short_code"] else "")
            or self._next_short_code(host)
        )

        # Preserve user-edited alias / role / current_task_id when daemon sync sends empty values
        def pick(key: str, default: Any = "") -> Any:
            if key in data and data[key] is not None and data[key] != "":
                return data[key]
            if existing is not None:
                return existing[key]
            return default

        status = data.get("status") or (existing["status"] if existing else "idle")
        summary = data.get("summary") if data.get("summary") is not None else (
            existing["summary"] if existing else ""
        )
        # Update activity timestamp if status or summary changed or newly created
        activity_changed = (
            existing is None
            or status != existing["status"]
            or (summary and summary != existing["summary"])
            or data.get("touch_activity", False)
        )
        last_activity_at = now if activity_changed else existing["last_activity_at"]

        git_info = (
            data["git_info"]
            if "git_info" in data and data["git_info"] is not None
            else (json.loads(existing["git_info_json"]) if existing else {})
        )
        meta = (
            {**(json.loads(existing["meta_json"]) if existing else {}), **data.get("meta", {})}
            if isinstance(data.get("meta"), dict)
            else (json.loads(existing["meta_json"]) if existing else {})
        )
        auto_wake = (
            int(bool(data["auto_wake_enabled"]))
            if "auto_wake_enabled" in data and data["auto_wake_enabled"] is not None
            else (existing["auto_wake_enabled"] if existing else 1)
        )
        archived = (
            int(bool(data["archived"]))
            if "archived" in data and data["archived"] is not None
            else (existing["archived"] if existing else 0)
        )

        final_sid = pick("session_id", "")
        final_source = (
            "daemon"
            if (existing is not None and existing["source"] == "daemon")
            else pick("source", "mcp")
        )
        final_wake = pick("wake_mode", "gui_notify")
        if (
            tool.lower() == "codex"
            and final_sid
            and final_wake == "gui_notify"
            and not data.get("wake_mode")
        ):
            final_wake = "codex_queue"

        with self._lock:
            self.conn.execute(
                """
                INSERT INTO agents(
                    id, short_code, host, tool, model, role, alias, window_label,
                    workdir, project_id, session_id, pid, wake_mode, source, status,
                    summary, current_task_id, git_info_json, meta_json,
                    auto_wake_enabled, archived, last_activity_at, last_seen, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    short_code = excluded.short_code,
                    host = excluded.host,
                    tool = excluded.tool,
                    model = excluded.model,
                    role = excluded.role,
                    alias = excluded.alias,
                    window_label = excluded.window_label,
                    workdir = excluded.workdir,
                    project_id = excluded.project_id,
                    session_id = excluded.session_id,
                    pid = excluded.pid,
                    wake_mode = excluded.wake_mode,
                    source = excluded.source,
                    status = excluded.status,
                    summary = excluded.summary,
                    current_task_id = excluded.current_task_id,
                    git_info_json = excluded.git_info_json,
                    meta_json = excluded.meta_json,
                    auto_wake_enabled = excluded.auto_wake_enabled,
                    archived = excluded.archived,
                    last_activity_at = excluded.last_activity_at,
                    last_seen = excluded.last_seen
                """,
                (
                    agent_id,
                    short_code,
                    host,
                    tool,
                    pick("model", ""),
                    pick("role", ""),
                    pick("alias", ""),
                    pick("window_label", ""),
                    workdir or (existing["workdir"] if existing else ""),
                    project_id if (data.get("project_id") or workdir or not existing) else existing["project_id"],
                    final_sid,
                    data.get("pid") if "pid" in data else (existing["pid"] if existing else None),
                    final_wake,
                    final_source,
                    status,
                    summary,
                    data.get("current_task_id") if "current_task_id" in data and data["current_task_id"] is not None else (existing["current_task_id"] if existing else ""),
                    json.dumps(git_info, ensure_ascii=False),
                    json.dumps(meta, ensure_ascii=False),
                    auto_wake,
                    archived,
                    last_activity_at,
                    now,
                    existing["created_at"] if existing else now,
                ),
            )
        return self.get_agent(agent_id)  # type: ignore

    def patch_agent(self, agent_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        existing = self.get_agent(agent_id)
        if not existing:
            return None
        merged = {
            "id": agent_id,
            "host": patch.get("host", existing["host"]),
            "tool": patch.get("tool", existing["tool"]),
            "model": patch.get("model", existing["model"]),
            "role": patch.get("role", existing["role"]),
            "alias": patch.get("alias", existing["alias"]),
            "window_label": patch.get("window_label", existing["window_label"]),
            "workdir": patch.get("workdir", existing["workdir"]),
            "project_id": patch.get("project_id", existing["project_id"]),
            "session_id": patch.get("session_id", existing["session_id"]),
            "pid": patch.get("pid", existing["pid"]),
            "wake_mode": patch.get("wake_mode", existing["wake_mode"]),
            "status": patch.get("status", existing["status"]),
            "summary": patch.get("summary", existing["summary"]),
            "current_task_id": patch.get("current_task_id", existing["current_task_id"]),
            "auto_wake_enabled": patch.get("auto_wake_enabled", existing["auto_wake_enabled"]),
            "archived": patch.get("archived", existing["archived"]),
        }
        return self.upsert_agent(merged)

    def mark_missing_daemon_agents_offline(
        self, host: str, active_ids: List[str]
    ) -> None:
        now = utc_now_iso()
        rows = self._fetchall(
            "SELECT id FROM agents WHERE host = ? AND source = 'daemon' AND archived = 0 AND status != 'offline'",
            (host.upper(),),
        )
        active_set = set(active_ids)
        with self._lock:
            for r in rows:
                if r["id"] not in active_set:
                    self.conn.execute(
                        "UPDATE agents SET status = 'offline', last_seen = ? WHERE id = ?",
                        (now, r["id"]),
                    )

    def get_agent(self, agent_id: str) -> Optional[Dict[str, Any]]:
        row = self._fetchone("SELECT * FROM agents WHERE id = ?", (agent_id,))
        return self._hydrate_agent(row) if row else None

    def find_agent_by_ref(self, ref: str) -> Optional[Dict[str, Any]]:
        """Lookup agent by exact id, short_code (e.g. W1), or alias."""
        if not ref:
            return None
        ref_clean = ref.strip().lstrip("#@")
        row = self._fetchone(
            """
            SELECT * FROM agents
            WHERE id = ? OR UPPER(short_code) = UPPER(?) OR LOWER(alias) = LOWER(?)
            ORDER BY archived ASC, last_seen DESC LIMIT 1
            """,
            (ref_clean, ref_clean, ref_clean),
        )
        return self._hydrate_agent(row) if row else None

    def list_agents(self, include_archived: bool = False) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM agents"
        if not include_archived:
            sql += " WHERE archived = 0"
        sql += " ORDER BY CASE status WHEN 'needs_human' THEN 0 WHEN 'running' THEN 1 WHEN 'idle' THEN 2 ELSE 3 END, last_seen DESC"
        rows = self._fetchall(sql)
        unread_map = self._unread_counts_by_agent()
        out = []
        for r in rows:
            item = self._hydrate_agent(r)
            item["unread_count"] = unread_map.get(item["id"], 0)
            out.append(item)
        return out

    def _unread_counts_by_agent(self) -> Dict[str, int]:
        rows = self._fetchall(
            """
            SELECT target_agent_id, COUNT(*) AS cnt
            FROM deliveries
            WHERE read_at = '' AND state NOT IN ('rejected', 'stored_no_wake')
            GROUP BY target_agent_id
            """
        )
        return {r["target_agent_id"]: int(r["cnt"]) for r in rows}

    def _hydrate_agent(self, row: Dict[str, Any]) -> Dict[str, Any]:
        settings = self.get_settings()
        stuck_secs = settings["stuck_alert_minutes"] * 60
        stuck = False
        # Only flag stuck on active CLI/MCP tasks, never on idle desktop app windows
        if row["status"] == "running" and row.get("wake_mode") != "gui_notify":
            try:
                t_act = datetime.strptime(
                    row["last_activity_at"], "%Y-%m-%dT%H:%M:%SZ"
                ).replace(tzinfo=timezone.utc).timestamp()
                if time.time() - t_act > stuck_secs:
                    stuck = True
            except ValueError:
                pass
        display_name = (
            row["alias"]
            or row["window_label"]
            or f"{row['host']} · {row['tool']}"
        )
        return {
            "id": row["id"],
            "short_code": row["short_code"],
            "display_name": display_name,
            "host": row["host"],
            "tool": row["tool"],
            "model": row["model"],
            "role": row["role"],
            "alias": row["alias"],
            "window_label": row["window_label"],
            "workdir": row["workdir"],
            "project_id": row["project_id"],
            "session_id": row["session_id"],
            "pid": row["pid"],
            "wake_mode": row["wake_mode"],
            "source": row["source"],
            "status": row["status"],
            "stuck": stuck,
            "summary": row["summary"],
            "current_task_id": row["current_task_id"],
            "git_info": json.loads(row.get("git_info_json") or "{}"),
            "meta": json.loads(row.get("meta_json") or "{}"),
            "auto_wake_enabled": bool(row["auto_wake_enabled"]),
            "archived": bool(row["archived"]),
            "last_activity_at": row["last_activity_at"],
            "last_seen": row["last_seen"],
            "created_at": row["created_at"],
        }

    # ---------- Tasks ----------

    def upsert_task(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        tid = (data.get("id") or data.get("task_id") or "").strip() or new_id("task")
        existing = self._fetchone("SELECT * FROM tasks WHERE id = ?", (tid,))
        project_id = (
            data.get("project_id")
            or (existing["project_id"] if existing else "general")
        )
        if not self.get_project(project_id):
            project_id = "general"
        code = (
            data.get("code")
            if data.get("code") is not None
            else (existing["code"] if existing else tid.upper()[-6:])
        )
        title = (
            data.get("title")
            or (existing["title"] if existing else f"任务 {code}")
        )
        status = data.get("status") or (existing["status"] if existing else "in_progress")
        priority = data.get("priority") or (existing["priority"] if existing else "normal")
        owner = (
            data.get("owner_agent_id")
            if data.get("owner_agent_id") is not None
            else (existing["owner_agent_id"] if existing else "")
        )
        spec_md = (
            data.get("spec_md")
            if data.get("spec_md") is not None
            else (existing["spec_md"] if existing else "")
        )
        result_md = (
            data.get("result_md")
            if data.get("result_md") is not None
            else (existing["result_md"] if existing else "")
        )
        checklist = (
            data["checklist"]
            if "checklist" in data and data["checklist"] is not None
            else (json.loads(existing["checklist_json"]) if existing else [])
        )
        git_obj = (
            data["git"]
            if "git" in data and data["git"] is not None
            else (json.loads(existing["git_json"]) if existing else {})
        )

        with self._lock:
            self.conn.execute(
                """
                INSERT INTO tasks(
                    id, project_id, code, title, status, priority, owner_agent_id,
                    spec_md, result_md, checklist_json, git_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    project_id = excluded.project_id,
                    code = excluded.code,
                    title = excluded.title,
                    status = excluded.status,
                    priority = excluded.priority,
                    owner_agent_id = excluded.owner_agent_id,
                    spec_md = excluded.spec_md,
                    result_md = excluded.result_md,
                    checklist_json = excluded.checklist_json,
                    git_json = excluded.git_json,
                    updated_at = excluded.updated_at
                """,
                (
                    tid,
                    project_id,
                    code,
                    title,
                    status,
                    priority,
                    owner,
                    spec_md,
                    result_md,
                    json.dumps(checklist, ensure_ascii=False),
                    json.dumps(git_obj, ensure_ascii=False),
                    existing["created_at"] if existing else now,
                    now,
                ),
            )
            # Ensure task has a dedicated discussion thread
            th_id = f"th_{tid}"
            self.conn.execute(
                """
                INSERT OR IGNORE INTO threads(id, project_id, task_id, title, channel_type, participants_json, auto_hops, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'task', '[]', 0, ?, ?)
                """,
                (th_id, project_id, tid, f"[{code}] {title}", now, now),
            )
            self.conn.execute(
                "UPDATE threads SET title = ?, project_id = ?, updated_at = ? WHERE id = ?",
                (f"[{code}] {title}", project_id, now, th_id),
            )
            if owner:
                self.conn.execute(
                    "UPDATE agents SET current_task_id = ? WHERE id = ?",
                    (tid, owner),
                )
        return self.get_task(tid)  # type: ignore

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        row = self._fetchone("SELECT * FROM tasks WHERE id = ?", (task_id,))
        return self._hydrate_task(row) if row else None

    def list_tasks(self, project_id: str = "") -> List[Dict[str, Any]]:
        if project_id:
            rows = self._fetchall(
                "SELECT * FROM tasks WHERE project_id = ? ORDER BY updated_at DESC",
                (project_id,),
            )
        else:
            rows = self._fetchall("SELECT * FROM tasks ORDER BY updated_at DESC")
        return [self._hydrate_task(r) for r in rows]

    @staticmethod
    def _hydrate_task(row: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "project_id": row["project_id"],
            "code": row["code"],
            "title": row["title"],
            "status": row["status"],
            "priority": row["priority"],
            "owner_agent_id": row["owner_agent_id"],
            "spec_md": row["spec_md"],
            "result_md": row["result_md"],
            "checklist": json.loads(row.get("checklist_json") or "[]"),
            "git": json.loads(row.get("git_json") or "{}"),
            "thread_id": f"th_{row['id']}",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # ---------- Threads & Messages ----------

    def ensure_thread(
        self,
        thread_id: str = "",
        project_id: str = "general",
        task_id: str = "",
        title: str = "",
        channel_type: str = "project",
    ) -> Dict[str, Any]:
        now = utc_now_iso()
        if not thread_id:
            if task_id:
                thread_id = f"th_{task_id}"
                channel_type = "task"
            else:
                thread_id = f"ch_{project_id or 'general'}"
                channel_type = "project"
        existing = self._fetchone("SELECT * FROM threads WHERE id = ?", (thread_id,))
        if existing:
            return self._hydrate_thread(existing)
        if not title:
            p = self.get_project(project_id)
            title = f"# {p['name'] if p else project_id} 主频道"
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO threads(id, project_id, task_id, title, channel_type, participants_json, auto_hops, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, '[]', 0, ?, ?)
                """,
                (thread_id, project_id, task_id, title, channel_type, now, now),
            )
        return self._hydrate_thread(
            self._fetchone("SELECT * FROM threads WHERE id = ?", (thread_id,))  # type: ignore
        )

    def list_threads(self, project_id: str = "") -> List[Dict[str, Any]]:
        if project_id:
            rows = self._fetchall(
                "SELECT * FROM threads WHERE project_id = ? ORDER BY CASE channel_type WHEN 'project' THEN 0 ELSE 1 END, updated_at DESC",
                (project_id,),
            )
        else:
            rows = self._fetchall(
                "SELECT * FROM threads ORDER BY CASE channel_type WHEN 'project' THEN 0 ELSE 1 END, updated_at DESC"
            )
        return [self._hydrate_thread(r) for r in rows]

    def get_thread(self, thread_id: str) -> Optional[Dict[str, Any]]:
        row = self._fetchone("SELECT * FROM threads WHERE id = ?", (thread_id,))
        return self._hydrate_thread(row) if row else None

    def set_thread_hops(self, thread_id: str, hops: int) -> None:
        self._exec(
            "UPDATE threads SET auto_hops = ?, updated_at = ? WHERE id = ?",
            (hops, utc_now_iso(), thread_id),
        )

    @staticmethod
    def _hydrate_thread(row: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "project_id": row["project_id"],
            "task_id": row["task_id"],
            "title": row["title"],
            "channel_type": row["channel_type"],
            "participants": json.loads(row.get("participants_json") or "[]"),
            "auto_hops": int(row["auto_hops"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def create_message(
        self,
        thread_id: str,
        project_id: str,
        task_id: str,
        from_agent_id: str,
        from_label: str,
        to_agent_id: str,
        to_label: str,
        msg_type: str,
        body_md: str,
        attachments: List[Dict[str, Any]],
        expect_reply: bool,
        hop_count: int,
        approval_status: str,
        approval_reason: str,
    ) -> Dict[str, Any]:
        now = utc_now_iso()
        mid = new_id("msg")
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO messages(
                    id, thread_id, project_id, task_id, from_agent_id, from_label,
                    to_agent_id, to_label, msg_type, body_md, attachments_json,
                    expect_reply, hop_count, approval_status, approval_reason, approved_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?)
                """,
                (
                    mid,
                    thread_id,
                    project_id,
                    task_id,
                    from_agent_id,
                    from_label,
                    to_agent_id,
                    to_label,
                    msg_type,
                    body_md,
                    json.dumps(attachments or [], ensure_ascii=False),
                    1 if expect_reply else 0,
                    hop_count,
                    approval_status,
                    approval_reason,
                    now,
                ),
            )
            self.conn.execute(
                "UPDATE threads SET auto_hops = ?, updated_at = ? WHERE id = ?",
                (hop_count, now, thread_id),
            )
        return self.get_message(mid)  # type: ignore

    def get_message(self, message_id: str) -> Optional[Dict[str, Any]]:
        row = self._fetchone("SELECT * FROM messages WHERE id = ?", (message_id,))
        if not row:
            return None
        return self._hydrate_message(row)

    def list_messages(
        self,
        thread_id: str = "",
        project_id: str = "",
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        limit = max(1, min(500, int(limit)))
        if thread_id:
            rows = self._fetchall(
                "SELECT * FROM messages WHERE thread_id = ? ORDER BY created_at ASC LIMIT ?",
                (thread_id, limit),
            )
        elif project_id:
            rows = self._fetchall(
                "SELECT * FROM messages WHERE project_id = ? ORDER BY created_at DESC LIMIT ?",
                (project_id, limit),
            )
            rows.reverse()
        else:
            rows = self._fetchall(
                "SELECT * FROM messages ORDER BY created_at DESC LIMIT ?", (limit,)
            )
            rows.reverse()
        return [self._hydrate_message(r) for r in rows]

    def update_message_approval(
        self, message_id: str, status: str, approved_by: str = "human"
    ) -> Optional[Dict[str, Any]]:
        self._exec(
            "UPDATE messages SET approval_status = ?, approved_by = ? WHERE id = ?",
            (status, approved_by, message_id),
        )
        return self.get_message(message_id)

    def _hydrate_message(self, row: Dict[str, Any]) -> Dict[str, Any]:
        deliveries = self._fetchall(
            "SELECT * FROM deliveries WHERE message_id = ? ORDER BY created_at ASC",
            (row["id"],),
        )
        return {
            "id": row["id"],
            "thread_id": row["thread_id"],
            "project_id": row["project_id"],
            "task_id": row["task_id"],
            "from_agent_id": row["from_agent_id"],
            "from_label": row["from_label"],
            "to_agent_id": row["to_agent_id"],
            "to_label": row["to_label"],
            "msg_type": row["msg_type"],
            "body_md": row["body_md"],
            "attachments": json.loads(row.get("attachments_json") or "[]"),
            "expect_reply": bool(row["expect_reply"]),
            "hop_count": int(row["hop_count"]),
            "approval_status": row["approval_status"],
            "approval_reason": row["approval_reason"],
            "approved_by": row["approved_by"],
            "deliveries": deliveries,
            "created_at": row["created_at"],
        }

    # ---------- Deliveries ----------

    def bind_new_chat(self, message_id: str, ticket: str, agent: Dict[str, Any]) -> None:
        """Move the first message and its delivery to the verified session together."""
        label = f"[{agent['short_code']} · WIN·Antigravity] {agent['display_name']}"
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                d = self.conn.execute(
                    """UPDATE deliveries SET target_agent_id=?, state='delivered',
                       detail='新聊天已登记，首信已放入收件箱', updated_at=?
                       WHERE message_id=? AND target_agent_id=? AND state='opening_chat'""",
                    (agent["id"], utc_now_iso(), message_id, ticket),
                )
                m = self.conn.execute(
                    """UPDATE messages SET to_agent_id=?, to_label=?
                       WHERE id=? AND to_agent_id=? AND approval_status IN ('not_required','approved')""",
                    (agent["id"], label, message_id, ticket),
                )
                if d.rowcount != 1 or m.rowcount != 1:
                    raise ValueError("新聊天登记已失效")
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

    def expire_interrupted_chats(self) -> None:
        self._exec(
            """UPDATE deliveries SET state='failed', detail='服务重启，未确认新聊天，未投递', updated_at=?
               WHERE state='opening_chat'""", (utc_now_iso(),),
        )

    def create_delivery(
        self,
        message_id: str,
        target_agent_id: str,
        target_host: str,
        state: str,
        detail: str = "",
    ) -> Dict[str, Any]:
        now = utc_now_iso()
        did = new_id("dlv")
        self._exec(
            """
            INSERT INTO deliveries(id, message_id, target_agent_id, target_host, state, detail, read_at, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, '', ?, ?)
            """,
            (did, message_id, target_agent_id, target_host, state, detail, now, now),
        )
        return self._fetchone("SELECT * FROM deliveries WHERE id = ?", (did,))  # type: ignore

    def update_delivery(
        self, delivery_id: str, state: str, detail: str = "", mark_read: bool = False
    ) -> Optional[Dict[str, Any]]:
        now = utc_now_iso()
        if mark_read:
            self._exec(
                "UPDATE deliveries SET state = ?, detail = ?, read_at = ?, updated_at = ? WHERE id = ?",
                (state, detail, now, now, delivery_id),
            )
        else:
            self._exec(
                "UPDATE deliveries SET state = ?, detail = ?, updated_at = ? WHERE id = ?",
                (state, detail, now, delivery_id),
            )
        return self._fetchone("SELECT * FROM deliveries WHERE id = ?", (delivery_id,))

    def get_deliveries_for_message(self, message_id: str) -> List[Dict[str, Any]]:
        return self._fetchall(
            "SELECT * FROM deliveries WHERE message_id = ? ORDER BY created_at ASC",
            (message_id,),
        )

    def get_agent_inbox(
        self, agent_id: str, include_read: bool = False, limit: int = 30
    ) -> List[Dict[str, Any]]:
        sql = """
            SELECT d.id AS delivery_id, d.state AS delivery_state, d.detail AS delivery_detail,
                   d.read_at, m.*
            FROM deliveries d
            JOIN messages m ON m.id = d.message_id
            WHERE d.target_agent_id = ?
              AND d.state NOT IN ('awaiting_approval', 'rejected')
        """
        params: List[Any] = [agent_id]
        if not include_read:
            sql += " AND d.read_at = ''"
        sql += " ORDER BY m.created_at DESC LIMIT ?"
        params.append(limit)
        rows = self._fetchall(sql, tuple(params))
        out = []
        for r in rows:
            out.append(
                {
                    "delivery_id": r["delivery_id"],
                    "delivery_state": r["delivery_state"],
                    "delivery_detail": r["delivery_detail"],
                    "read_at": r["read_at"],
                    "message": {
                        "id": r["id"],
                        "thread_id": r["thread_id"],
                        "project_id": r["project_id"],
                        "task_id": r["task_id"],
                        "from_agent_id": r["from_agent_id"],
                        "from_label": r["from_label"],
                        "to_agent_id": r["to_agent_id"],
                        "to_label": r["to_label"],
                        "msg_type": r["msg_type"],
                        "body_md": r["body_md"],
                        "attachments": json.loads(r.get("attachments_json") or "[]"),
                        "expect_reply": bool(r["expect_reply"]),
                        "created_at": r["created_at"],
                    },
                }
            )
        out.reverse()
        return out

    def mark_message_read(self, agent_id: str, message_id: str) -> int:
        now = utc_now_iso()
        cur = self._exec(
            """
            UPDATE deliveries
            SET read_at = ?, state = CASE WHEN state IN ('pending','dispatching','delivered','notified_gui') THEN 'read' ELSE state END,
                updated_at = ?
            WHERE target_agent_id = ? AND message_id = ?
            """,
            (now, now, agent_id, message_id),
        )
        return cur.rowcount

    def list_pending_approvals(self) -> List[Dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM messages WHERE approval_status = 'pending' ORDER BY created_at DESC"
        )
        return [self._hydrate_message(r) for r in rows]

    # ---------- Locks ----------

    def _purge_expired_locks(self) -> None:
        self._exec("DELETE FROM locks WHERE expires_at <= ?", (time.time(),))

    def list_locks(self) -> List[Dict[str, Any]]:
        self._purge_expired_locks()
        rows = self._fetchall("SELECT * FROM locks ORDER BY resource ASC")
        now_ts = time.time()
        for r in rows:
            r["auto_detected"] = bool(r["auto_detected"])
            r["ttl_remaining_sec"] = max(0, int(r["expires_at"] - now_ts))
        return rows

    def acquire_lock(
        self,
        resource: str,
        owner_agent_id: str,
        owner_label: str = "",
        host: str = "",
        reason: str = "",
        ttl_seconds: int = 300,
        auto_detected: bool = False,
    ) -> Dict[str, Any]:
        self._purge_expired_locks()
        res = resource.strip()
        existing = self._fetchone("SELECT * FROM locks WHERE resource = ?", (res,))
        now_ts = time.time()
        if existing and existing["owner_agent_id"] != owner_agent_id:
            return {
                "ok": False,
                "conflict": True,
                "holder": {
                    **existing,
                    "auto_detected": bool(existing["auto_detected"]),
                    "ttl_remaining_sec": max(0, int(existing["expires_at"] - now_ts)),
                },
            }
        now = utc_now_iso()
        exp = now_ts + max(15, min(7200, int(ttl_seconds)))
        self._exec(
            """
            INSERT INTO locks(resource, owner_agent_id, owner_label, host, reason, auto_detected, acquired_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(resource) DO UPDATE SET
                owner_label = excluded.owner_label,
                host = excluded.host,
                reason = excluded.reason,
                auto_detected = excluded.auto_detected,
                expires_at = excluded.expires_at
            """,
            (
                res,
                owner_agent_id,
                owner_label or owner_agent_id,
                host.upper(),
                reason,
                1 if auto_detected else 0,
                existing["acquired_at"] if existing else now,
                exp,
            ),
        )
        lock = self._fetchone("SELECT * FROM locks WHERE resource = ?", (res,))
        return {"ok": True, "conflict": False, "lock": lock}

    def release_lock(
        self, resource: str, owner_agent_id: str = "", force: bool = False
    ) -> Dict[str, Any]:
        self._purge_expired_locks()
        res = resource.strip()
        existing = self._fetchone("SELECT * FROM locks WHERE resource = ?", (res,))
        if not existing:
            return {"ok": True, "released": False}
        if not force and owner_agent_id and existing["owner_agent_id"] != owner_agent_id:
            return {
                "ok": False,
                "error": f"Lock held by {existing['owner_label']} ({existing['owner_agent_id']})",
            }
        self._exec("DELETE FROM locks WHERE resource = ?", (res,))
        return {"ok": True, "released": True}

    def sync_auto_locks(
        self, host: str, active_locks: List[Dict[str, Any]], ttl_seconds: int = 60
    ) -> None:
        self._purge_expired_locks()
        h = host.upper()
        active_resources = set()
        for item in active_locks:
            res = item["resource"]
            active_resources.add(res)
            self.acquire_lock(
                resource=res,
                owner_agent_id=item.get("owner_agent_id") or f"system-{h.lower()}",
                owner_label=item.get("owner_label") or f"{h} 自动检测",
                host=h,
                reason=item.get("reason") or "进程运行中",
                ttl_seconds=ttl_seconds,
                auto_detected=True,
            )
        # Clear auto_detected locks on this host that are no longer present
        existing = self._fetchall(
            "SELECT resource FROM locks WHERE host = ? AND auto_detected = 1", (h,)
        )
        for r in existing:
            if r["resource"] not in active_resources:
                self._exec("DELETE FROM locks WHERE resource = ?", (r["resource"],))

    # ---------- Terminal Logs ----------

    def append_terminal_lines(
        self, agent_id: str, lines: List[str], stream: str = "stdout", max_keep: int = 300
    ) -> None:
        if not lines:
            return
        now = utc_now_iso()
        with self._lock:
            self.conn.executemany(
                "INSERT INTO terminal_logs(agent_id, stream, line, created_at) VALUES (?, ?, ?, ?)",
                [(agent_id, stream, ln[:2000], now) for ln in lines],
            )
            # Prune old lines per agent
            self.conn.execute(
                """
                DELETE FROM terminal_logs
                WHERE agent_id = ? AND id NOT IN (
                    SELECT id FROM terminal_logs WHERE agent_id = ? ORDER BY id DESC LIMIT ?
                )
                """,
                (agent_id, agent_id, max_keep),
            )

    def get_terminal_logs(self, agent_id: str, limit: int = 150) -> List[Dict[str, Any]]:
        rows = self._fetchall(
            "SELECT id, stream, line, created_at FROM terminal_logs WHERE agent_id = ? ORDER BY id DESC LIMIT ?",
            (agent_id, max(1, min(500, limit))),
        )
        rows.reverse()
        return rows

    # ---------- Token Monitoring & Alerts ----------

    def record_token_sample(
        self,
        agent_id: str,
        host: str,
        tool: str,
        total_tokens: int,
        effective_tokens: int,
        output_tokens: int,
        delta_total: int,
        delta_effective: int,
        delta_output: int,
        rate_limit_used_pct: Optional[float] = None,
        ts_epoch: Optional[float] = None,
    ) -> None:
        ts = float(ts_epoch if ts_epoch is not None else time.time())
        now = utc_now_iso()
        self._exec(
            """
            INSERT INTO token_samples(
                agent_id, host, tool, total_tokens, effective_tokens, output_tokens,
                delta_total, delta_effective, delta_output, rate_limit_used_pct, ts_epoch, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                agent_id,
                host.upper(),
                tool,
                int(total_tokens),
                int(effective_tokens),
                int(output_tokens),
                int(delta_total),
                int(delta_effective),
                int(delta_output),
                float(rate_limit_used_pct) if rate_limit_used_pct is not None else None,
                ts,
                now,
            ),
        )

    def get_latest_token_sample(self, agent_id: str) -> Optional[Dict[str, Any]]:
        return self._fetchone(
            "SELECT * FROM token_samples WHERE agent_id = ? ORDER BY ts_epoch DESC, id DESC LIMIT 1",
            (agent_id,),
        )

    def query_token_deltas(self, since_epoch: float) -> List[Dict[str, Any]]:
        return self._fetchall(
            """
            SELECT
                agent_id,
                MAX(host) AS host,
                MAX(tool) AS tool,
                SUM(delta_total) AS delta_total,
                SUM(delta_effective) AS delta_effective,
                SUM(delta_output) AS delta_output,
                MAX(total_tokens) AS latest_total,
                MAX(effective_tokens) AS latest_effective,
                MAX(output_tokens) AS latest_output,
                MAX(rate_limit_used_pct) AS rate_limit_used_pct,
                MIN(ts_epoch) AS first_ts,
                MAX(ts_epoch) AS latest_ts,
                COUNT(*) AS sample_count
            FROM token_samples
            WHERE ts_epoch >= ?
            GROUP BY agent_id
            """,
            (float(since_epoch),),
        )

    def query_token_all_time(self) -> List[Dict[str, Any]]:
        return self._fetchall(
            """
            SELECT
                agent_id,
                MAX(host) AS host,
                MAX(tool) AS tool,
                MAX(total_tokens) AS latest_total,
                MAX(effective_tokens) AS latest_effective,
                MAX(output_tokens) AS latest_output,
                SUM(delta_total) AS sum_delta_total,
                SUM(delta_effective) AS sum_delta_effective,
                SUM(delta_output) AS sum_delta_output,
                MAX(rate_limit_used_pct) AS rate_limit_used_pct,
                MIN(ts_epoch) AS first_ts,
                MAX(ts_epoch) AS latest_ts,
                COUNT(*) AS sample_count
            FROM token_samples
            GROUP BY agent_id
            """
        )

    def query_token_timeseries(
        self, since_epoch: float, bucket_seconds: int
    ) -> List[Dict[str, Any]]:
        bsec = max(60, int(bucket_seconds))
        return self._fetchall(
            """
            SELECT
                CAST(ts_epoch / ? AS INTEGER) * ? AS bucket_epoch,
                SUM(delta_total) AS delta_total,
                SUM(delta_effective) AS delta_effective,
                SUM(delta_output) AS delta_output,
                COUNT(DISTINCT agent_id) AS active_agents
            FROM token_samples
            WHERE ts_epoch >= ?
            GROUP BY bucket_epoch
            ORDER BY bucket_epoch ASC
            """,
            (bsec, bsec, float(since_epoch)),
        )

    def prune_token_samples(self, older_than_epoch: float) -> None:
        self._exec("DELETE FROM token_samples WHERE ts_epoch < ?", (float(older_than_epoch),))

    def record_token_alert(
        self,
        rule_id: str,
        title: str,
        body: str,
        agent_id: str = "",
        host: str = "",
        delta_effective: int = 0,
        delta_total: int = 0,
        channel: str = "",
        delivery_ok: bool = False,
        delivery_detail: str = "",
        ts_epoch: Optional[float] = None,
    ) -> Dict[str, Any]:
        aid = new_id("talert")
        ts = float(ts_epoch if ts_epoch is not None else time.time())
        now = utc_now_iso()
        self._exec(
            """
            INSERT INTO token_alerts(
                id, agent_id, host, rule_id, title, body, delta_effective, delta_total,
                channel, delivery_ok, delivery_detail, ts_epoch, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                aid,
                agent_id,
                host.upper() if host else "",
                rule_id,
                title,
                body,
                int(delta_effective),
                int(delta_total),
                channel,
                1 if delivery_ok else 0,
                delivery_detail[:300],
                ts,
                now,
            ),
        )
        row = self._fetchone("SELECT * FROM token_alerts WHERE id = ?", (aid,))
        if row:
            row["delivery_ok"] = bool(row["delivery_ok"])
        return row or {"id": aid, "rule_id": rule_id, "title": title, "body": body}

    def list_token_alerts(self, limit: int = 30) -> List[Dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM token_alerts ORDER BY ts_epoch DESC, id DESC LIMIT ?",
            (max(1, min(200, limit)),),
        )
        for r in rows:
            r["delivery_ok"] = bool(r["delivery_ok"])
        return rows

    def get_last_human_activity_epoch(self) -> Optional[float]:
        row = self._fetchone(
            "SELECT created_at FROM messages WHERE from_agent_id = 'human' ORDER BY created_at DESC LIMIT 1"
        )
        if not row or not row.get("created_at"):
            return None
        try:
            dt = datetime.strptime(row["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc
            )
            return dt.timestamp()
        except Exception:
            return None

    def get_agent_max_auto_hops(self, agent_id: str) -> int:
        row = self._fetchone(
            """
            SELECT MAX(t.auto_hops) AS max_hops
            FROM threads t
            WHERE t.id IN (
                SELECT DISTINCT thread_id FROM messages
                WHERE from_agent_id = ? OR to_agent_id = ?
            )
            """,
            (agent_id, agent_id),
        )
        return int(row["max_hops"]) if row and row["max_hops"] is not None else 0
