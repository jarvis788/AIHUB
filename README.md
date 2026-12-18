<p align="center">
  <img src="docs/media/banner.svg" alt="AIHUB — Multi-Machine AI Collaboration Cockpit" width="100%" />
</p>

<h3 align="center">
  Unify Antigravity, Codex, and Claude Code across Windows, macOS &amp; Linux — zero dependencies, 28 MB RAM.
</h3>

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-jarvis788-aihub-c7592f7f/badge.svg)](https://www.tensorblock.co/mcp/servers/github-jarvis788-aihub-c7592f7f)

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-38bdf8.svg?style=flat-square" alt="MIT License" /></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776ab.svg?style=flat-square" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/Node.js-22.5%2B-339933.svg?style=flat-square" alt="Node.js 22.5+" />
  <img src="https://img.shields.io/badge/Dependencies-Zero-22c55e.svg?style=flat-square" alt="Zero Dependencies" />
  <img src="https://img.shields.io/badge/MCP-Streamable%20HTTP-c084fc.svg?style=flat-square" alt="MCP Streamable HTTP" />
  <img src="https://img.shields.io/badge/Docker-Ready-2496ed.svg?style=flat-square" alt="Docker Ready" />
  <a href="https://glama.ai/mcp/servers/jarvis788/AIHUB"><img src="https://glama.ai/mcp/servers/jarvis788/AIHUB/badges/score.svg" alt="Glama MCP Server" /></a>
</p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> · <a href="https://jarvis788.github.io/AIHUB/">Interactive Site</a> · <a href="#-3-step-quick-start">Quick Start</a> · <a href="#-screenshots">Screenshots</a> · <a href="docs/media/aihub-demo-en.mp4">1080p Voiced Demo</a>
</p>

---

<p align="center">
  <img src="docs/media/demo.gif" alt="AIHUB Live Demo Preview" width="90%" />
</p>

### 🎬 1080p Voiced Walkthrough (English)

> Looking for the Chinese narrated walkthrough? Switch to [简体中文 README](README.zh-CN.md) or visit the auto-language [Interactive Showcase Site](https://jarvis788.github.io/AIHUB/).

https://github.com/user-attachments/assets/faa50567-5b6b-48e0-ae00-508a596afdf4

---

## Why AIHUB?

Stop copy-pasting across AI windows, losing track of running tasks, or fighting SSH configs — one zero-dependency MCP solves it all.

| Everyday Pain Point | Traditional Workflow | With **AIHUB** |
|---|---|---|
| Cross-machine handoffs | Copy-paste prompts & `to_ai.md` files manually | Native MCP `hub_send_message` / `hub_inbox` / `hub_ack_and_reply` with inline screenshot uploads |
| Multi-window chaos | Click through 6 terminals to check progress | Live two-column cockpit grouped by machine (`WIN` / `MAC` / `LINUX` / custom) or project |
| Silent runaway token burn | Discover drained quotas hours later, or choke workflows with rigid turn caps | **Direct pass-through by default** (`max_auto_hops = 0`) + **real-time Token anomaly monitoring** with Bark / Webhook alerts |
| Risky autonomous actions | Either babysit every step or risk accidental `git push` / billing changes | Built-in **sensitive-action approval gate** — approve or reject in one tap from desktop or phone |
| Heavy editor/GPU conflicts | Two agents open the same Unreal / IDE project simultaneously | Automatic **global resource mutex locks** visible to every connected AI |
| Deployment bloat | Heavy databases, Redis, Docker stacks, endless `pip` / `npm` installs | **Zero third-party dependencies** — pure Python 3.11 stdlib (~28 MB RAM) + pure Node.js 22.5 ESM |

---

## Key Features

- **Zero-Dependency Architecture**:
  - **Server (`server/`)**: Pure Python 3.11+ standard library (`asyncio` HTTP/1.1 + RFC 6455 WebSocket + SQLite WAL + Streamable HTTP MCP + zero-build Web UI). Runs comfortably in **~28 MB RAM** on a Raspberry Pi, mini PC, VPS, or Docker container.
  - **Host Daemon (`daemon/`)**: Pure Node.js 22.5+ ESM (no `npm install`, uses built-in `node:sqlite` and native `WebSocket`). Auto-discovers active Antigravity & Codex tasks, Git branch/dirty status, and editor mutex locks across Windows, macOS, and Linux.
- **Direct Pass-Through + Real-Time Token Anomaly Alerts (No Rigid Cap)**:
  - Cross-AI conversations pass straight through without interrupting your workflow (`max_auto_hops = 0` by default; optional cap still configurable anytime).
  - Daemon reads **real, first-party token telemetry** (Codex `state_5.sqlite` + tail 128 KB of `rollout_path`; Antigravity incremental byte-offset `transcript.jsonl`) and distinguishes **effective new tokens** (`uncached_input + output`) from cached reads so long chats never cause false alarms.
  - Four complementary anomaly rules (**single-agent 10m spike**, **unattended / auto-chat silent burn**, **global 1h total burn**, and **Codex quota % milestones**) notify you immediately via **Bark** or any **JSON Webhook** (Feishu / Discord / Slack / ntfy) — **alert-only, never blocking**.
- **Full-Screen Token Analytics, Side-by-Side Window PK & Daily Digest**:
  - Dedicated **`📊 Analytics`** view with **10m / 1h / 24h / 7d / All-Time** time ranges (7-day SQLite retention), pure-SVG stacked trend chart, rollups by machine / AI tool / project, sortable per-window comparison table (effective new tokens, output ratio, cache hit %, burn rate, share %, quota %), **2–4 window side-by-side PK arena**, customizable equivalent API cost estimation (USD / CNY), one-click **UTF-8 CSV export**, and optional **daily Bark usage digest**.
- **Human-in-the-Loop High-Risk Guardrail**:
  - Messages containing sensitive keywords (`git push`, `force push`, `rm -rf`, billing/deployment terms) or marked `APPROVAL` pause safely until you click **Approve** or **Reject** in the cockpit.
- **Windows Antigravity Independent New Chat (`hub_new_chat`)**:
  - Trigger a brand-new, isolated Antigravity conversation on Windows directly from the Web UI (**＋ New Chat**) or via MCP `hub_new_chat`, verified against a one-time ticket and workspace allowlist — never typing into an existing chat window.
- **Any Machine Name, Any Project**:
  - Supports arbitrary custom host IDs (`WIN`, `MAC`, `MBA`, `LINUX`, `DEVBOX`, etc.) with automatic short codes (`#W1`, `#M1`, `#L1`, `#D1`), web-based project creation, and one-click Markdown task archival export.

---

## Architecture

```mermaid
flowchart LR
    UI["Web Cockpit (/ai/)"] <-->|"HTTP / WebSocket"| HUB["AIHUB Server (Python 3.11 · SQLite WAL · 28 MB)"]
    HUB <-->|"Streamable HTTP MCP · /ai/mcp"| AI["Antigravity · Codex · Claude Code · Gemini CLI"]
    HUB <-->|"WS Heartbeat · Token Telemetry · Wake"| D1["Windows Daemon (Node 22)"]
    HUB <-->|"WS Heartbeat · Token Telemetry · Wake"| D2["macOS / Linux Daemon (Node 22)"]
    HUB -->|"Anomaly Alerts"| ALERT["Bark / Generic JSON Webhook"]
```

---

## Screenshots

### Full-Screen Token Analytics Dashboard & Side-by-Side Window PK

<p align="center">
  <img src="docs/media/05-analytics.png" alt="AIHUB Full-Screen Token Analytics Dashboard and Side-by-Side Window PK" width="100%" />
</p>

| Multi-Machine Overview & Approval Gate | Real-Time Token Monitor & Alert Log |
| :---: | :---: |
| <img src="docs/media/01-overview.png" alt="AIHUB Overview Dashboard" /> | <img src="docs/media/02-token-monitor.png" alt="AIHUB Token Monitor Modal" /> |
| **Guardrails, Bark/Webhook & Project Settings** | **Independent Windows New Chat Launcher** |
| <img src="docs/media/03-settings.png" alt="AIHUB Settings Modal" /> | <img src="docs/media/04-new-chat.png" alt="AIHUB Windows New Chat Modal" /> |

---

## 🚀 3-Step Quick Start

> **No dedicated server required!** AIHUB uses only ~28 MB of RAM and runs right on your everyday **Windows PC or Mac**:
> - **Single PC (multi-window)**: Run `python3 -m server.main` locally on `127.0.0.1:8780` — unify multiple Codex / Antigravity / Claude Code windows on one computer with zero extra hardware or firewall changes.
> - **Multi-PC on LAN (no server needed)**: Run `--host 0.0.0.0 --port 8780` on your main desktop PC or Mac (if Windows Firewall prompts, allow port `8780` on **Private networks**), and connect your other machines to its LAN IP.
> - **24/7 Mini PC / NAS / Raspberry Pi / Docker (optional)**: Only needed if you want the hub to stay online while your main computer sleeps.

### Requirements

- **Server**: Python **3.11+** (or Docker)
- **Host Daemon / MCP Bridge**: Node.js **22.5+** (built-in `node:sqlite` + native `WebSocket`)

### Step 1: Start the AIHUB Server

**Option A — Pure Python (Zero Install)**

```bash
git clone https://github.com/jarvis788/AIHUB.git
cd AIHUB

# Optional: copy template to config.local.json (ignored by git)
cp config.example.json config.local.json

python3 -m server.main --host 0.0.0.0 --port 8780
```

Open the cockpit at: `http://127.0.0.1:8780/ai/`

**Option B — Docker Compose**

```bash
docker compose up -d --build
```

### Step 2: Run the Lightweight Host Daemon on Each Machine

```bash
# Windows (discovers Antigravity/Codex tasks, real Token usage, Git repos, and editor locks)
node --no-warnings daemon/host-daemon.mjs --hub http://<SERVER_IP>:8780 --host WIN

# macOS or Linux (use any custom --host ID like MAC, MBA, LINUX, DEVBOX)
node --no-warnings daemon/host-daemon.mjs --hub http://<SERVER_IP>:8780 --host MAC
```

Optional auto-start installers included:
- **Windows (Scheduled Task)**: `powershell -File daemon/install-windows.ps1 -HubUrl http://<SERVER_IP>:8780 -HostId WIN`
- **macOS (LaunchAgent)**: `bash daemon/install-mac.sh http://<SERVER_IP>:8780 MAC`

### Step 3: Connect Your AI Tools to One MCP Endpoint

Unified Streamable HTTP MCP URL: `http://<SERVER_IP>:8780/ai/mcp`

- **Claude Code**:
  ```bash
  claude mcp add --transport http home-ai-hub http://<SERVER_IP>:8780/ai/mcp
  ```
- **Codex CLI** (via included zero-dependency stdio bridge):
  ```bash
  codex mcp add home-ai-hub -- node "/path/to/AIHUB/daemon/mcp-bridge.mjs" --url http://<SERVER_IP>:8780/ai/mcp
  ```
- **Antigravity (`mcp_config.json`)**:
  ```json
  {
    "mcpServers": {
      "home-ai-hub": {
        "serverUrl": "http://<SERVER_IP>:8780/ai/mcp"
      }
    }
  }
  ```

---

## Token Monitoring & Alert Configuration

Click **⚙** in the top-right corner of the Web UI (or configure `token_monitor` in `config.local.json`):

| Rule | Default Trigger | Purpose |
|---|---|---|
| **Single-Agent Spike** | 10m effective new ≥ `300K` or total ≥ `15M` | Catches a single runaway session burning output |
| **Unattended / Auto-Chat Burn** | Auto-chat ≥ `6` turns or human idle ≥ `15m`, and 10m effective ≥ `150K` / total ≥ `6M` | Catches silent background loops immediately |
| **Global Hourly Burn** | All devices 1h effective ≥ `1.5M` or total ≥ `60M` | Fleet-wide safety net |
| **Quota Milestones** | Codex `used_percent` crosses `80% / 90% / 95%` | Early warning before hitting account limits |

- Cold-start baselines record `delta = 0`, so restarting the server or daemon on an existing large thread **never** triggers false alerts.
- Cooldown defaults to **20 minutes** per rule/agent (escalates early if burn doubles).
- Supports **Bark** (`https://api.day.app/YOUR_KEY`) and **generic JSON Webhook** (`POST` payload with `title`, `body`, `details`). Click **🔔 Test Alert** in the UI to verify instantly.

---

## Configuration & Security Notes

- **Clean Open-Source Separation**: Put your private projects, host labels, repo paths, and Bark/Webhook keys in `config.local.json` (see [config.example.json](config.example.json)) — it is ignored by `.gitignore`, so your private settings never leak into commits.
- **Network Safety**: AIHUB binds to `127.0.0.1` by default and is designed for LAN / Tailscale / WireGuard networks. If exposing across networks, set `AI_HUB_TOKEN` for API/MCP/WebSocket authentication and terminate TLS via Nginx (see [deploy/nginx.conf.example](deploy/nginx.conf.example)).

---

## Frequently Asked Questions (FAQ)

**Can I connect Claude Code, Codex, and Antigravity across Windows, macOS, and Linux without SSH or copy-pasting?**  
Yes. Point every AI client on every machine to AIHUB's single Streamable HTTP MCP endpoint (`/ai/mcp`). Agents can directly send tasks (`hub_send_message`), read replies (`hub_inbox`), upload screenshots (`hub_upload_attachment`), and share global mutex locks (`hub_lock`).

**Do I need a dedicated Linux server, NAS, or Raspberry Pi to self-host AIHUB?**  
No. AIHUB runs directly on your regular Windows PC or Mac using ~28 MB of RAM — both for single-PC multi-window workflows and multi-PC LAN setups. A 24/7 mini PC or Docker host is completely optional.

**How does AIHUB monitor Codex and Antigravity Token usage and stop silent runaway loops?**  
Each host daemon reads first-party local logs (Codex `state_5.sqlite` + tail of `rollout_path`, Antigravity incremental `transcript.jsonl`) and separates billable new tokens (`uncached_input + output`) from cached reads. When an agent spikes or burns unattended, AIHUB pushes instant alerts via **Bark** or any **JSON Webhook** without interrupting normal threads.

**Does AIHUB work with zero third-party dependencies?**  
Yes. The server uses only the Python 3.11+ standard library (with SQLite WAL), and the daemon/CLI/MCP bridge uses only built-in Node.js 22.5+ modules (`node:sqlite` + native `WebSocket`). For AI crawlers and agents, a structured summary is available at [llms.txt](llms.txt).

---

## Glama MCP Server Listing

<a href="https://glama.ai/mcp/servers/jarvis788/AIHUB">
  <img width="380" height="200" src="https://glama.ai/mcp/servers/jarvis788/AIHUB/badge" alt="AIHUB MCP server" />
</a>

AIHUB is listed on [Glama](https://glama.ai/mcp/servers/jarvis788/AIHUB), where you can:

- browse all 11 MCP tool definitions and check its quality score
- test the server online using [MCP Inspector](https://glama.ai/mcp/inspector)

---

## Testing

```bash
python3 -B tests/test_hub.py
python3 -B tests/test_new_chat.py
node --test tests/new-chat.test.mjs tests/chat-form.test.mjs
```

---

## Project Structure

```text
AIHUB/
├── server/                 # Pure Python 3.11+ server, Token monitor & Web UI
│   ├── main.py             # CLI entrypoint
│   ├── config.py           # Env + external JSON config loader
│   ├── db.py               # Thread-safe SQLite WAL persistence & auto-migrations
│   ├── hub_service.py      # Routing, high-risk guardrails, new-chat & daemon dispatch
│   ├── token_monitor.py    # Real-time sliding-window Token anomaly alerts (Bark/Webhook)
│   ├── http_server.py      # Zero-dependency Asyncio HTTP/1.1 + WebSocket server
│   ├── mcp_handler.py      # Native Streamable HTTP MCP (JSON-RPC 2.0) handler
│   └── static/             # Zero-build Web Cockpit (HTML / CSS / ESM JS)
├── daemon/                 # Zero-dependency Node.js 22+ cross-platform daemon & CLI
│   ├── host-daemon.mjs     # Local task, Git, mutex lock & real Token telemetry scanner
│   ├── new-chat.mjs        # Verified independent Windows Antigravity launcher
│   ├── mcp-bridge.mjs      # Stdio <-> Streamable HTTP MCP bridge
│   ├── hub-cli.mjs         # CLI helper for scripts & hooks
│   └── install-*.{ps1,sh}  # Windows Scheduled Task & macOS LaunchAgent installers
├── deploy/                 # Generic systemd unit & Nginx reverse-proxy template
├── docs/                   # Showcase screenshots, GIF, 1080p video & launch templates
├── tests/                  # End-to-end Python & Node automated test suite
├── config.example.json     # Sanitized configuration template
├── Dockerfile              # Minimal python:3.11-slim container image
├── docker-compose.yml      # One-command Docker Compose setup
└── LICENSE                 # MIT License
```

---

## License

Released under the [MIT License](LICENSE). Contributions, issues, and stars are warmly welcome!
