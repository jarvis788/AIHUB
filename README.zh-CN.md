<p align="center">
  <img src="docs/media/banner.svg" alt="AIHUB — 多机多 AI 统一协作中枢" width="100%" />
</p>

<h3 align="center">
  把 Windows、macOS、Linux 上的 Antigravity、Codex、Claude Code 连成一体 —— 零依赖、仅占 28 MB 内存。
</h3>

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-jarvis788-aihub-c7592f7f/badge.svg)](https://www.tensorblock.co/mcp/servers/github-jarvis788-aihub-c7592f7f)

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-38bdf8.svg?style=flat-square" alt="MIT License" /></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776ab.svg?style=flat-square" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/Node.js-22.5%2B-339933.svg?style=flat-square" alt="Node.js 22.5+" />
  <img src="https://img.shields.io/badge/Dependencies-Zero-22c55e.svg?style=flat-square" alt="零依赖" />
  <img src="https://img.shields.io/badge/MCP-Streamable%20HTTP-c084fc.svg?style=flat-square" alt="MCP Streamable HTTP" />
  <img src="https://img.shields.io/badge/Docker-Ready-2496ed.svg?style=flat-square" alt="Docker Ready" />
  <a href="https://glama.ai/mcp/servers/jarvis788/AIHUB"><img src="https://glama.ai/mcp/servers/jarvis788/AIHUB/badges/score.svg" alt="Glama MCP Server" /></a>
</p>

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong> · <a href="https://jarvis788.github.io/AIHUB/">双语宣传官网</a> · <a href="#-3-分钟快速上手">快速上手</a> · <a href="#-实机界面截图">界面截图</a> · <a href="docs/media/aihub-demo-zh.mp4">1080p 中文有声演示</a>
</p>

---

<p align="center">
  <img src="docs/media/demo.gif" alt="AIHUB 动态演示预览" width="90%" />
</p>

### 🎬 完整 1080p 中文有声讲解视频

> 想看英文配音版？可切换至 [English README](README.md) 或打开支持按浏览器语言自动切换的 [双语宣传官网](https://jarvis788.github.io/AIHUB/)。

https://github.com/user-attachments/assets/46d55c00-c7ef-45b8-9f02-74ea235a2897

---

## 为什么做 AIHUB？

多终端同时用多个 AI 写代码时，告别不停复制粘贴、跟不上进度和繁琐 SSH 配置 —— 用一个零依赖 MCP 一次性搞定。

| 日常痛点 | 传统手工方式 | 使用 **AIHUB** 之后 |
|---|---|---|
| 跨机器交接任务 | 手动写 `to_ai.md`、复制粘贴、发剪贴板传图 | 所有 AI 共用一个 MCP 端点，直接 `hub_send_message` 派单、交稿、传截图 |
| 多窗口状态混乱 | 一台台切屏幕点开十几个黑框框查进度 | 浏览器一屏总览所有设备与任务卡，支持按电脑 / 按项目分组 |
| 莫名超额烧 Token | 额度耗尽才发现，或被死板的“几轮上限”打断思路 | **默认不限轮数直接放行**（`max_auto_hops = 0`）+ **真实 Token 异常监控**，超额秒推 Bark / Webhook |
| 高危动作怕失控 | 要么全程死盯，要么担心 AI 偷偷 `git push` 或花钱 | 内置**敏感操作拍板闸门**，电脑或手机网页一键批准 / 驳回 |
| 重型工程撞车 | 两个 AI 同时打开同一个 Unreal / IDE 工程 | 自动探测并维护**全局资源互斥锁**，开工前先查锁防撞车 |
| 部署沉重复杂 | 装一堆数据库、Redis、前端构建链、`pip`/`npm` 依赖 | **纯标准库零依赖** —— Python 3.11 服务端仅占 ~28 MB 内存 + Node 22 零安装后台 |

---

## 核心特性

- **真正零依赖、极致轻量**：
  - **服务端 (`server/`)**：纯 Python 3.11+ 标准库（`asyncio` HTTP/1.1 + RFC 6455 WebSocket + SQLite WAL + 原生 Streamable HTTP MCP + 零构建网页看板），在低配小主机 / Docker 里常驻内存仅约 **28 MB**。
  - **跨平台后台 (`daemon/`)**：纯 Node.js 22.5+ ESM（零 `npm install`，使用内置 `node:sqlite` 和原生 `WebSocket`），支持 Windows / macOS / Linux。
- **默认直通放行 + 真实 Token 异常消耗监控（Bark / Webhook 告警）**：
  - 默认**取消 AI 互聊轮数限制**（`max_auto_hops = 0`，仍可在网页随时设回上限），不打断正常多轮深度协作。
  - 后台只读采集 **Codex**（`state_5.sqlite` + `rollout` 尾部 128 KB）与 **Antigravity**（`transcript.jsonl` 字节偏移增量）的**第一手真实 Token 数据**，自动区分「**有效新增 Token**（非缓存输入 + 输出）」与「**含缓存总吞吐**」，避免长上下文误报。
  - 4 条互补异常规则（单窗口 10 分钟暴增 / 无人值守或连续自动互聊后台消耗 / 全设备 1 小时总消耗 / Codex 周期配额跨越 80%·90%·95%），触发即推 **Bark** 或通用 **JSON Webhook**（适配飞书 / Discord / Slack / ntfy），**只提醒、不限制**。
- **独立全屏 Token 用量对比分析大屏、窗口 PK & 每日日报**：
  - 顶部一键切换 **`📊 用量分析`** 全屏大屏：支持 **`近 10 分钟` / `近 1 小时` / `近 24 小时` / `近 7 天` / `会话累计`**（采样默认保留 7 天）、纯 SVG 分时段趋势柱图、按电脑 / 按 AI 工具 / 按项目分组对比条、全列可排序对比明细表（有效新增、输出占比、缓存命中率%、占全局比例、消耗速率、周期配额%）。
  - 支持勾选 **2–4 个窗口并排 PK**（自动标出最省 Token / 缓存命中最高 / 消耗主力）、自定义单价与汇率的**等效 API 参考费用（人民币 / 美元）**、一键 **导出 Excel 友好 CSV**，以及可选的**每日定时 Bark 用量日报**。
- **高危动作审批闸门 & 全局互斥锁**：
  - 命中 `git push`、`rm -rf`、付款、改路由等关键词或 `APPROVAL` 类型消息自动挂起，等待人类点「批准放行」或「驳回」。
- **Windows Antigravity 独立新聊天 (`hub_new_chat`)**：
  - 从网页「＋ 新聊天」或 MCP `hub_new_chat` 可直接在 Windows 拉起全新的 Antigravity 独立会话，通过一次性登记编号与工作目录核对后自动投递首信和附件，绝不往已有聊天里乱打字。
- **任意设备名 & 网页在线管项目**：
  - 支持任意自定义机器标识（如 `WIN`、`MAC`、`MBA`、`LINUX`、`DEVBOX`），自动分配短号（`#W1`、`#M1`、`#L1`、`#D1`）；可在网页设置里直接新增项目、在线测试推送、导出任务 Markdown 归档。

---

## 系统架构

```mermaid
flowchart LR
    UI["Web 驾驶舱 (/ai/)"] <-->|"HTTP / WebSocket"| HUB["AIHUB 服务端 (Python 3.11 · SQLite WAL · 28 MB)"]
    HUB <-->|"Streamable HTTP MCP · /ai/mcp"| AI["Antigravity · Codex · Claude Code · Gemini CLI"]
    HUB <-->|"WS 心跳 · 真实 Token · 唤醒"| D1["Windows 后台 (Node 22)"]
    HUB <-->|"WS 心跳 · 真实 Token · 唤醒"| D2["macOS / Linux 后台 (Node 22)"]
    HUB -->|"异常消耗告警"| ALERT["Bark / 通用 JSON Webhook"]
```

---

## 📷 实机界面截图

### 全屏 Token 用量对比分析大屏 & 多窗口并排 PK

<p align="center">
  <img src="docs/media/05-analytics.png" alt="AIHUB 全屏 Token 用量对比分析与多窗口 PK 大屏" width="100%" />
</p>

| 多设备任务总览 & 高危审批拍板 | 实时 Token 监控与异常告警记录 |
| :---: | :---: |
| <img src="docs/media/01-overview.png" alt="AIHUB 总览驾驶舱" /> | <img src="docs/media/02-token-monitor.png" alt="AIHUB Token 监控弹窗" /> |
| **护栏放行、Bark/Webhook 与项目管理** | **Windows 独立新聊天一键发起** |
| <img src="docs/media/03-settings.png" alt="AIHUB 设置弹窗" /> | <img src="docs/media/04-new-chat.png" alt="AIHUB 新聊天弹窗" /> |

---

## 🚀 3 分钟快速上手

> **不需要单独买服务器！** AIHUB 服务端仅占约 **28 MB 内存**，直接跑在你日常用的 **Windows 台式机或 Mac 主机**上即可：
> - **单台电脑也能用**：本机直接跑 `python3 -m server.main`（默认 `127.0.0.1:8780`），不用改防火墙，即可让同一台电脑上的多个 Codex / Antigravity / Claude Code 窗口互通、监控 Token 与上工程锁。
> - **多台电脑局域网直连（无需额外主机）**：选一台常用的主力电脑运行 `--host 0.0.0.0 --port 8780`（如 Windows 弹出防火墙提示，勾选**专用网络**放行 `8780` 端口即可），另一台电脑直接连这台主机的局域网 IP。
> - **NAS / 树莓派 / 小主机 / Docker（纯可选项）**：只是为了在你主力机休眠时依然 7×24 小时在线，**并非必须**。

### 环境要求

- **服务端**：Python **3.11+**（或 Docker）
- **各机后台 / MCP 桥接**：Node.js **22.5+**（使用内置 `node:sqlite` 与原生 `WebSocket`）

### 第一步：启动 AIHUB 服务端

**方式 A：纯 Python 直接运行（免装任何包）**

```bash
git clone https://github.com/jarvis788/AIHUB.git
cd AIHUB

# 可选：复制模板为 config.local.json 自定义项目与推送（已加入 .gitignore）
cp config.example.json config.local.json

python3 -m server.main --host 0.0.0.0 --port 8780
```

浏览器打开：`http://127.0.0.1:8780/ai/`

**方式 B：Docker Compose 一行启动**

```bash
docker compose up -d --build
```

### 第二步：在每台开发机启动轻量后台 Daemon

```bash
# Windows（自动扫描 Antigravity / Codex 任务、真实 Token、Git 仓库与工程锁）
node --no-warnings daemon/host-daemon.mjs --hub http://<SERVER_IP>:8780 --host WIN

# macOS / Linux（--host 支持任意自定义设备名，如 MAC、MBA、LINUX、DEVBOX）
node --no-warnings daemon/host-daemon.mjs --hub http://<SERVER_IP>:8780 --host MAC
```

如需开机自启，仓库已附带脚本：
- **Windows（交互式计划任务）**：`powershell -File daemon/install-windows.ps1 -HubUrl http://<SERVER_IP>:8780 -HostId WIN`
- **macOS（LaunchAgent）**：`bash daemon/install-mac.sh http://<SERVER_IP>:8780 MAC`

### 第三步：给所有 AI 客户端接入统一 MCP

统一 MCP 地址：`http://<SERVER_IP>:8780/ai/mcp`

- **Claude Code**：
  ```bash
  claude mcp add --transport http home-ai-hub http://<SERVER_IP>:8780/ai/mcp
  ```
- **Codex CLI**（通过内置零依赖 stdio 桥接器）：
  ```bash
  codex mcp add home-ai-hub -- node "/path/to/AIHUB/daemon/mcp-bridge.mjs" --url http://<SERVER_IP>:8780/ai/mcp
  ```
- **Antigravity (`mcp_config.json`)**：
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

## Token 监控与告警规则说明

在网页右上角点 **⚙**（或在 `config.local.json` 里配置 `token_monitor`）即可自定义：

| 异常规则 | 默认阈值（可随时改） | 用途 |
|---|---|---|
| **单窗口短时暴增** | 10 分钟有效新增 ≥ `300K` 或含缓存总吞吐 ≥ `15M` | 抓单个窗口死循环或狂刷输出 |
| **无人值守 / 后台静默消耗** | 连续自动互聊 ≥ `6` 轮或人离开 ≥ `15` 分钟，且 10 分钟有效新增 ≥ `150K` / 总吞吐 ≥ `6M` | 专抓没人盯着时的“莫名消耗” |
| **全设备小时兜底** | 所有设备 1 小时有效新增 ≥ `1.5M` 或总吞吐 ≥ `60M` | 防止多机并发把额度刷空 |
| **周期配额水位** | Codex 账号周期配额跨过 `80% / 90% / 95%` | 提前预警余量 |

- **防误报设计**：首次启动仅记录基线（`delta = 0`），不会把历史老对话当成突增；同窗口同规则默认冷却 **20 分钟**（若消耗翻倍则提前升级提醒）。
- 支持 **Bark**（`https://api.day.app/你的Key`）和 **通用 JSON Webhook**，设置页点「**🔔 保存并测试推送**」可立即验证手机是否收到。

---

## 隐私配置与安全建议

- **代码与私人配置分离**：把你自己的项目目录、设备显示名、Bark Key 写入 `config.local.json`（参考 [config.example.json](config.example.json)），已被 `.gitignore` 屏蔽，日常开发和开源同步完全不串味。
- **网络安全**：默认监听 `127.0.0.1`，建议仅在局域网或 Tailscale / WireGuard 内网使用；如需跨网访问，务必设置环境变量 `AI_HUB_TOKEN` 开启鉴权，并通过 Nginx（参考 [deploy/nginx.conf.example](deploy/nginx.conf.example)）配 HTTPS 反向代理。

---

## 常见问题 (FAQ)

**可以让 Windows、Mac 和 Linux 上的 Codex、Claude Code、Antigravity 不靠 SSH 直接互通吗？**  
可以。所有电脑上的 AI 只需接入同一个 Streamable HTTP MCP 地址（`/ai/mcp`），即可直接跨机派单、回传结果、上传截图与查询全局工程互斥锁，彻底告别手动复制粘贴。

**使用 AIHUB 必须单独买小服务器或树莓派吗？**  
不需要。服务端仅占约 28 MB 内存，直接跑在你日常用的 Windows 台式机或 Mac 主机上即可，单台电脑多窗口互通或局域网多机直连都能用；NAS / 小主机 / Docker 只是为了 24 小时不关机的可选项。

**放开 AI 互聊轮数限制后，怎么防止后台偷偷烧光 Token？**  
各机后台只读采集 Codex（`state_5.sqlite` 与 `rollout` 尾部）和 Antigravity（`transcript.jsonl`）的真实消耗，自动区分非缓存有效新增与缓存读取；一旦出现单窗口暴增、无人值守持续消耗或周期配额跨越 80/90/95%，立刻推 **Bark** 或通用 **JSON Webhook** 告警（只提醒不中断）。

**真的不需要装任何第三方依赖吗？**  
是的。服务端纯 Python 3.11+ 标准库，后台与 MCP 桥接纯 Node.js 22.5+ 内置模块，免 `pip`、免 `npm install`。面向 AI 搜索与 Agent 的结构化摘要文件见 [llms.txt](llms.txt)。

---

## Glama MCP 目录收录

<a href="https://glama.ai/mcp/servers/jarvis788/AIHUB">
  <img width="380" height="200" src="https://glama.ai/mcp/servers/jarvis788/AIHUB/badge" alt="AIHUB MCP server" />
</a>

AIHUB 已被 [Glama MCP 目录](https://glama.ai/mcp/servers/jarvis788/AIHUB) 收录，你可以在页面上：

- 浏览全部 11 个 MCP 工具定义并查看质量评分
- 直接使用 [MCP Inspector](https://glama.ai/mcp/inspector) 在线测试服务

---

## 自动化测试

```bash
python3 -B tests/test_hub.py
python3 -B tests/test_new_chat.py
node --test tests/new-chat.test.mjs tests/chat-form.test.mjs
```

---

## 开源协议

基于 [MIT License](LICENSE) 开源，欢迎 Star、Fork 和提交 Issue / PR！
