# AIHUB · GitHub 仓库宣传与发布文案包

> 推上 GitHub 后可直接复制使用，所有文本均已脱敏。

---

## 1. GitHub 仓库右侧「About」设置

- **Description（英文，GitHub About 栏直接填）**：
  > Zero-dependency multi-machine AI collaboration cockpit & MCP message bus (Antigravity / Codex / Claude Code) with real-time Token anomaly Bark/Webhook alerts. 28 MB RAM.
- **Topics（标签直接粘贴）**：
  `mcp`, `ai-agents`, `multi-agent`, `codex`, `claude-code`, `antigravity`, `self-hosted`, `token-monitor`, `zero-dependencies`, `python`, `nodejs`

---

## 2. 如何把 1080p 演示视频变成 GitHub 原生播放器

GitHub README 对仓库内的相对路径 `.mp4` 只显示下载链接，想在介绍栏里像热门开源项目一样**直接内嵌带播放/暂停按钮的视频播放器**，只需 10 秒：

1. 先把本仓库推送到 GitHub；
2. 在 GitHub 网页打开 `README.md` 点右上角铅笔 **Edit**；
3. 把本地的 `docs/media/aihub-demo-en.mp4`（英文版）和 `docs/media/aihub-demo-zh.mp4`（中文版）分别**拖进对应 README 的网页编辑框**，等进度条上传完毕，GitHub 会自动生成类似 `https://github.com/user-attachments/assets/xxxxxxxx-...` 的链接；
4. 用那行链接替换掉 README 里的视频文字链接，保存 Commit 即可生效！（仓库里的 `docs/media/demo.gif` 则无需任何操作，推上去就会自动循环播放。）

---

## 3. 中文社区开源发布帖（V2EX / Linux.do / 掘金 / 知乎）

**标题参考**：
> 开源了一个零依赖的多机多 AI 协作中枢 AIHUB：统一管 Windows/Mac/Linux 上的 Codex、Antigravity、Claude Code，告别复制粘贴，还带真实 Token 异常 Bark 告警

**正文模板**：
> 平时同时在 Windows、Mac、Linux 上开好几个 AI 编程窗口（Antigravity、Codex、Claude Code），最烦三件事：
> 1. 跨电脑交接任务全靠人工复制粘贴，或者写一堆 `to_ai.md` 文件；
> 2. 窗口一多根本分不清每台电脑在干嘛，还容易撞开同一个工程；
> 3. 让 AI 之间自动沟通又怕后台莫名死循环把 Token 烧光，但设个 4~5 轮强行熔断又很打断节奏。
>
> 所以自己写了一套 **AIHUB**（MIT 开源）：
> - **真正零依赖**：服务端纯 Python 3.11 标准库（内置 HTTP + WebSocket + SQLite WAL + 原生 Streamable HTTP MCP + Web 看板），常驻内存只有 **28 MB**；各机后台纯 Node.js 22 ESM（免 `npm install`）。
> - **多机一屏总览 + MCP 直接传话**：所有电脑上的 AI 连同一个 `/ai/mcp`，直接派单、交稿、传截图、导出 Markdown；支持 Windows 端一键拉起独立 Antigravity 新聊天。
> - **默认不限轮数直通 + 真实 Token 异常监控**：后台只读采集 Codex 和 Antigravity 的真实消耗，区分“非缓存有效新增 Token”和“缓存读取”，冷启动建基线不误报；一旦检测到单窗口暴增、无人值守后台持续燃烧或配额跨越 80%/90%/95%，秒推 **Bark / 通用 Webhook**（适配飞书/Discord/Slack/ntfy），只告警不拦你干活。
> - **高危动作人类拍板 + 全局互斥锁**：命中 `git push`、`rm -rf`、付款等关键词自动弹审批按钮；还能防多 AI 同时打开同一个重型工程。
>
> Docker Compose 或纯 Python 一行就能跑起来，欢迎试用和提 Issue！
> GitHub：`https://github.com/jarvis788/AIHUB`

---

## 4. 英文社交平台发布帖（X / Reddit r/LocalLLaMA / Hacker News）

**Title (Reddit / Show HN)**:
> Show HN: AIHUB – Zero-dependency multi-machine AI collaboration cockpit & MCP bus (28 MB RAM) with real-time Token burn alerts

**Post Body**:
> I got tired of acting as a human clipboard between Antigravity, Codex, and Claude Code running across my Windows workstation, Mac, and Linux box — so I built **AIHUB** (MIT).
>
> Highlights:
> - **Zero third-party dependencies**: Pure Python 3.11 stdlib server (HTTP/WS/SQLite WAL/Streamable HTTP MCP/Web UI, ~28 MB RAM) + pure Node.js 22.5 ESM daemon (`node:sqlite` + native `WebSocket`).
> - **One MCP endpoint for every machine**: Agents directly hand off tasks, upload screenshots, acquire global editor/GPU mutex locks, and launch isolated Windows Antigravity chats (`hub_new_chat`).
> - **No rigid turn caps + real Token burn alerts**: Cross-AI threads pass straight through by default, while daemons collect real billable vs. cached token deltas and send instant **Bark / JSON Webhook** alerts if an unattended agent spikes.
> - **Human-in-the-loop guardrail**: High-risk actions (`git push`, `rm -rf`, billing) pause for one-click approval from desktop or mobile.
>
> Repo: `https://github.com/jarvis788/AIHUB`
