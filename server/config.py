"""Configuration and externalized defaults for AIHUB."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


DEFAULT_SENSITIVE_KEYWORDS: List[str] = [
    "git push",
    "force push",
    "强制推送",
    "购买",
    "付款",
    "付费",
    "修改路由",
    "改代理",
    "部署上线",
    "rm -rf",
]

DEFAULT_GENERAL_PROJECT: Dict[str, Any] = {
    "id": "general",
    "name": "通用 / 未分类",
    "description": "临时对话、跨项目杂项任务与未归类 AI 窗口",
    "win_path": "",
    "mac_path": "",
    "match_keywords": [],
    "color": "#94a3b8",
}

DEFAULT_PROJECTS: List[Dict[str, Any]] = [DEFAULT_GENERAL_PROJECT]

DEFAULT_HOST_LABELS: Dict[str, Dict[str, str]] = {
    "WIN": {"name": "Windows", "icon": "💻", "color": "#38bdf8"},
    "MAC": {"name": "Mac", "icon": "🍎", "color": "#c084fc"},
    "MBA": {"name": "MacBook", "icon": "💻", "color": "#fbbf24"},
    "LINUX": {"name": "Linux", "icon": "🐧", "color": "#34d399"},
    "SERVER": {"name": "Server", "icon": "🖥️", "color": "#34d399"},
}

DEFAULT_MODEL_PRICING: Dict[str, Dict[str, float]] = {
    "antigravity": {"uncached_input": 2.0, "cached_input": 0.20, "output": 12.0},
    "codex": {"uncached_input": 2.5, "cached_input": 0.25, "output": 10.0},
    "claude": {"uncached_input": 3.0, "cached_input": 0.30, "output": 15.0},
    "gemini": {"uncached_input": 1.25, "cached_input": 0.125, "output": 10.0},
    "default": {"uncached_input": 2.5, "cached_input": 0.25, "output": 10.0},
}

DEFAULT_TOKEN_MONITOR: Dict[str, Any] = {
    "enabled": True,
    "bark_url": "",
    "bark_group": "AIHUB",
    "webhook_url": "",
    "public_url": "",
    "window_minutes": 10,
    "retention_days": 7,
    "agent_effective_10m": 300_000,
    "agent_total_10m": 15_000_000,
    "unattended_effective_10m": 150_000,
    "unattended_total_10m": 6_000_000,
    "unattended_idle_minutes": 15,
    "unattended_auto_hops": 6,
    "global_effective_1h": 1_500_000,
    "global_total_1h": 60_000_000,
    "rate_limit_enabled": True,
    "rate_limit_pcts": [80, 90, 95],
    "cooldown_minutes": 20,
    "daily_digest_enabled": False,
    "daily_digest_hour": 22,
    "last_digest_date": "",
    "fx_cny": 7.2,
    "pricing": {k: dict(v) for k, v in DEFAULT_MODEL_PRICING.items()},
}

QUICK_LINKS: List[Dict[str, str]] = []


def _load_external_json(config_path: Optional[Path]) -> Dict[str, Any]:
    if not config_path or not config_path.is_file():
        return {}
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _discover_config_file() -> Optional[Path]:
    env_path = os.environ.get("AI_HUB_CONFIG", "").strip()
    if env_path:
        p = Path(env_path).expanduser().resolve()
        return p if p.is_file() else None
    repo_root = Path(__file__).resolve().parent.parent
    for name in ("config.local.json", "config.json"):
        cand = repo_root / name
        if cand.is_file():
            return cand
    return None


@dataclass
class HubConfig:
    host: str = "127.0.0.1"
    port: int = 8780
    db_path: Path = field(default_factory=lambda: Path("./data/hub.db"))
    uploads_dir: Path = field(default_factory=lambda: Path("./data/uploads"))
    static_dir: Path = field(
        default_factory=lambda: Path(__file__).resolve().parent / "static"
    )
    api_token: str = ""
    max_upload_bytes: int = 24 * 1024 * 1024  # 24 MB
    agent_offline_seconds: int = 45
    agent_stuck_seconds: int = 900  # 15 minutes
    default_lock_ttl_seconds: int = 300

    # Externalized UI & deployment customization (kept clean by default for open source)
    app_title: str = "AIHUB"
    home_link: Optional[Dict[str, str]] = None
    default_projects: List[Dict[str, Any]] = field(
        default_factory=lambda: [dict(DEFAULT_GENERAL_PROJECT)]
    )
    host_labels: Dict[str, Dict[str, str]] = field(
        default_factory=lambda: {k: dict(v) for k, v in DEFAULT_HOST_LABELS.items()}
    )
    sensitive_keywords: List[str] = field(
        default_factory=lambda: list(DEFAULT_SENSITIVE_KEYWORDS)
    )
    quick_links: List[Dict[str, str]] = field(default_factory=list)
    token_monitor_defaults: Dict[str, Any] = field(
        default_factory=lambda: dict(DEFAULT_TOKEN_MONITOR)
    )
    config_file: Optional[Path] = None

    @classmethod
    def from_env(cls, config_file: Optional[Path] = None) -> "HubConfig":
        cfg_path = config_file if config_file is not None else _discover_config_file()
        ext = _load_external_json(cfg_path)
        base = Path(os.environ.get("AI_HUB_DATA_DIR", "./data")).resolve()

        projects: List[Dict[str, Any]] = []
        raw_projects = ext.get("projects")
        if isinstance(raw_projects, list):
            for p in raw_projects:
                if isinstance(p, dict) and p.get("id"):
                    projects.append(dict(p))
        if not any(p.get("id") == "general" for p in projects):
            projects.append(dict(DEFAULT_GENERAL_PROJECT))

        host_labels = {k: dict(v) for k, v in DEFAULT_HOST_LABELS.items()}
        if isinstance(ext.get("hosts"), dict):
            for hk, hv in ext["hosts"].items():
                if isinstance(hv, dict):
                    host_labels[str(hk).upper()] = {
                        "name": str(hv.get("name") or hk),
                        "icon": str(hv.get("icon") or "🖥️"),
                        "color": str(hv.get("color") or "#38bdf8"),
                    }

        sensitive_keywords = list(DEFAULT_SENSITIVE_KEYWORDS)
        if isinstance(ext.get("sensitive_keywords"), list):
            cleaned = [str(x).strip() for x in ext["sensitive_keywords"] if str(x).strip()]
            if cleaned:
                sensitive_keywords = cleaned

        quick_links = [
            dict(x) for x in (ext.get("quick_links") or []) if isinstance(x, dict)
        ]

        tm_defaults = dict(DEFAULT_TOKEN_MONITOR)
        if isinstance(ext.get("token_monitor"), dict):
            tm_defaults.update(ext["token_monitor"])
        if os.environ.get("AI_HUB_BARK_URL", "").strip():
            tm_defaults["bark_url"] = os.environ["AI_HUB_BARK_URL"].strip()
        if os.environ.get("AI_HUB_WEBHOOK_URL", "").strip():
            tm_defaults["webhook_url"] = os.environ["AI_HUB_WEBHOOK_URL"].strip()
        if os.environ.get("AI_HUB_PUBLIC_URL", "").strip():
            tm_defaults["public_url"] = os.environ["AI_HUB_PUBLIC_URL"].strip()

        home_link = ext.get("home_link") if isinstance(ext.get("home_link"), dict) else None

        return cls(
            host=os.environ.get("AI_HUB_HOST", "127.0.0.1"),
            port=int(os.environ.get("AI_HUB_PORT", "8780")),
            db_path=Path(os.environ.get("AI_HUB_DB", str(base / "hub.db"))),
            uploads_dir=Path(
                os.environ.get("AI_HUB_UPLOADS", str(base / "uploads"))
            ),
            static_dir=Path(
                os.environ.get(
                    "AI_HUB_STATIC",
                    str(Path(__file__).resolve().parent / "static"),
                )
            ),
            api_token=os.environ.get("AI_HUB_TOKEN", "").strip(),
            app_title=str(ext.get("app_title") or "AIHUB"),
            home_link=home_link,
            default_projects=projects,
            host_labels=host_labels,
            sensitive_keywords=sensitive_keywords,
            quick_links=quick_links,
            token_monitor_defaults=tm_defaults,
            config_file=cfg_path,
        )
