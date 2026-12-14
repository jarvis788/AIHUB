"""Real-time Token usage monitoring & anomalous burn alerting (Bark / Webhook) for AIHUB."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from .db import HubDB, utc_now_iso


def format_tokens(n: int) -> str:
    val = int(n or 0)
    abs_v = abs(val)
    if abs_v >= 1_000_000:
        return f"{val / 1_000_000:.2f}M"
    if abs_v >= 1_000:
        return f"{val / 1_000:.1f}K"
    return str(val)


def _send_http_bark(
    bark_url: str,
    title: str,
    body: str,
    group: str = "AIHUB",
    public_url: str = "",
    timeout: float = 8.0,
) -> Tuple[bool, str]:
    base = bark_url.strip().rstrip("/")
    if not base:
        return False, "未配置 Bark 地址"
    enc_title = urllib.parse.quote(title, safe="")
    enc_body = urllib.parse.quote(body, safe="")
    params = {"group": group or "AIHUB", "ttl": "600"}
    if public_url.strip():
        params["url"] = public_url.strip()
    url = f"{base}/{enc_title}/{enc_body}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            return 200 <= status < 300, f"Bark HTTP {status}"
    except urllib.error.HTTPError as exc:
        return False, f"Bark HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        return False, f"Bark 请求失败: {exc}"


def _send_http_webhook(
    webhook_url: str,
    payload: Dict[str, Any],
    timeout: float = 8.0,
) -> Tuple[bool, str]:
    url = webhook_url.strip()
    if not url:
        return False, "未配置 Webhook 地址"
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=raw,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            return 200 <= status < 300, f"Webhook HTTP {status}"
    except urllib.error.HTTPError as exc:
        return False, f"Webhook HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        return False, f"Webhook 请求失败: {exc}"


NotifierFn = Callable[[Dict[str, Any], str, str, Dict[str, Any]], Awaitable[Tuple[bool, str, str]]]


async def default_notifier(
    tm_cfg: Dict[str, Any],
    title: str,
    body: str,
    details: Dict[str, Any],
) -> Tuple[bool, str, str]:
    """Send alert via configured Bark and/or generic JSON Webhook without blocking event loop."""
    bark_url = (tm_cfg.get("bark_url") or "").strip()
    webhook_url = (tm_cfg.get("webhook_url") or "").strip()
    group = (tm_cfg.get("bark_group") or "AIHUB").strip() or "AIHUB"
    public_url = (tm_cfg.get("public_url") or "").strip()

    channels: List[str] = []
    notes: List[str] = []
    any_ok = False

    if bark_url:
        ok, detail = await asyncio.to_thread(
            _send_http_bark, bark_url, title, body, group, public_url
        )
        channels.append("bark")
        notes.append(detail)
        any_ok = any_ok or ok

    if webhook_url:
        payload = {
            "event": "aihub.token_alert",
            "title": title,
            "body": body,
            "group": group,
            "public_url": public_url,
            "details": details,
            "ts": utc_now_iso(),
        }
        ok, detail = await asyncio.to_thread(_send_http_webhook, webhook_url, payload)
        channels.append("webhook")
        notes.append(detail)
        any_ok = any_ok or ok

    if not channels:
        return False, "none", "未配置 Bark 或 Webhook 推送地址（仅记录在看板）"
    return any_ok, "+".join(channels), " | ".join(notes)


class TokenMonitor:
    """Tracks monotonic per-agent Token usage and raises non-blocking anomaly alerts."""

    def __init__(self, db: HubDB, notifier: Optional[NotifierFn] = None):
        self.db = db
        self.notifier: NotifierFn = notifier or default_notifier
        # In-memory monotonic baselines: agent_id -> (total, effective, output)
        self._baselines: Dict[str, Tuple[int, int, int]] = {}
        # Cooldown tracking: (scope_key, rule_id) -> (last_alert_epoch, last_metric_val)
        self._cooldowns: Dict[Tuple[str, str], Tuple[float, float]] = {}
        # Rate-limit milestone tracking: (host, tool, milestone) -> last_alert_epoch
        self._quota_alerted: Dict[Tuple[str, str, int], float] = {}
        self._last_prune: float = 0.0

    def _get_baseline(self, agent_id: str) -> Optional[Tuple[int, int, int]]:
        if agent_id in self._baselines:
            return self._baselines[agent_id]
        row = self.db.get_latest_token_sample(agent_id)
        if row:
            base = (
                int(row["total_tokens"]),
                int(row["effective_tokens"]),
                int(row["output_tokens"]),
            )
            self._baselines[agent_id] = base
            return base
        return None

    def _can_alert(
        self,
        scope_key: str,
        rule_id: str,
        metric_val: float,
        now_epoch: float,
        cooldown_sec: float,
    ) -> bool:
        prev = self._cooldowns.get((scope_key, rule_id))
        if prev is None:
            return True
        last_ts, last_val = prev
        if now_epoch - last_ts >= cooldown_sec:
            return True
        # Escalation: alert early if burn doubled since last alert
        if last_val > 0 and metric_val >= last_val * 2.0:
            return True
        return False

    def _mark_alerted(
        self, scope_key: str, rule_id: str, metric_val: float, now_epoch: float
    ) -> None:
        self._cooldowns[(scope_key, rule_id)] = (now_epoch, float(metric_val))

    async def ingest_host_agents(
        self,
        host: str,
        agents: List[Dict[str, Any]],
        now_epoch: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        now = float(now_epoch if now_epoch is not None else time.time())
        settings = self.db.get_settings()
        tm = settings["token_monitor"]

        updated_agent_ids: List[str] = []
        agent_by_id: Dict[str, Dict[str, Any]] = {}
        quota_checks: List[Tuple[Dict[str, Any], float]] = []

        for ag in agents:
            aid = ag.get("id")
            if not aid:
                continue
            agent_by_id[aid] = ag
            meta = ag.get("meta") if isinstance(ag.get("meta"), dict) else {}
            tu = meta.get("token_usage")
            if not isinstance(tu, dict):
                continue
            total = int(tu.get("total_tokens") or 0)
            if total <= 0:
                continue
            out_tok = int(tu.get("output_tokens") or 0)
            if tu.get("effective_tokens") is not None:
                eff = int(tu.get("effective_tokens") or 0)
            else:
                uncached = int(tu.get("uncached_input_tokens") or 0)
                eff = uncached + out_tok if (uncached or out_tok) else int(round(total * 0.1))

            pct_raw = tu.get("rate_limit_used_pct")
            pct = float(pct_raw) if pct_raw is not None else None
            if pct is not None:
                quota_checks.append((ag, pct))

            prev = self._get_baseline(aid)
            if prev is None:
                # Cold start: establish baseline with zero delta so existing long chats don't false-alert
                d_total, d_eff, d_out = 0, 0, 0
            else:
                p_total, p_eff, p_out = prev
                if total < p_total:
                    # Counter reset (e.g. rotated transcript): re-baseline cleanly
                    d_total, d_eff, d_out = 0, 0, 0
                else:
                    d_total = total - p_total
                    d_eff = max(0, eff - p_eff)
                    d_out = max(0, out_tok - p_out)

            # Persist baseline on first sight or whenever tokens increased
            if prev is None or d_total > 0 or d_eff > 0 or d_out > 0:
                self._baselines[aid] = (total, eff, out_tok)
                self.db.record_token_sample(
                    agent_id=aid,
                    host=host,
                    tool=str(ag.get("tool") or ""),
                    total_tokens=total,
                    effective_tokens=eff,
                    output_tokens=out_tok,
                    delta_total=d_total,
                    delta_effective=d_eff,
                    delta_output=d_out,
                    rate_limit_used_pct=pct,
                    ts_epoch=now,
                )
                if d_total > 0 or d_eff > 0:
                    updated_agent_ids.append(aid)

        # Periodically prune >24h samples
        if now - self._last_prune >= 600:
            self._last_prune = now
            self.db.prune_token_samples(now - 86400)

        if not tm.get("enabled", True):
            return []

        return await self._evaluate_anomalies(
            tm=tm,
            updated_agent_ids=updated_agent_ids,
            agent_by_id=agent_by_id,
            quota_checks=quota_checks,
            now_epoch=now,
        )

    async def _fire_alert(
        self,
        tm: Dict[str, Any],
        rule_id: str,
        title: str,
        body: str,
        agent_id: str = "",
        host: str = "",
        delta_effective: int = 0,
        delta_total: int = 0,
        details: Optional[Dict[str, Any]] = None,
        now_epoch: Optional[float] = None,
    ) -> Dict[str, Any]:
        ok, channel, detail = await self.notifier(tm, title, body, details or {})
        logging.info(
            "AIHUB token alert [%s] ok=%s ch=%s: %s — %s (%s)",
            rule_id,
            ok,
            channel,
            title,
            body,
            detail,
        )
        return self.db.record_token_alert(
            rule_id=rule_id,
            title=title,
            body=body,
            agent_id=agent_id,
            host=host,
            delta_effective=delta_effective,
            delta_total=delta_total,
            channel=channel,
            delivery_ok=ok,
            delivery_detail=detail,
            ts_epoch=now_epoch,
        )

    async def _evaluate_anomalies(
        self,
        tm: Dict[str, Any],
        updated_agent_ids: List[str],
        agent_by_id: Dict[str, Dict[str, Any]],
        quota_checks: List[Tuple[Dict[str, Any], float]],
        now_epoch: float,
    ) -> List[Dict[str, Any]]:
        fired: List[Dict[str, Any]] = []
        win_min = int(tm.get("window_minutes", 10))
        win_sec = win_min * 60
        cooldown_sec = int(tm.get("cooldown_minutes", 20)) * 60

        if updated_agent_ids:
            short_rows = self.db.query_token_deltas(now_epoch - win_sec)
            short_map = {r["agent_id"]: r for r in short_rows}

            last_human_ts = self.db.get_last_human_activity_epoch()
            idle_sec_limit = int(tm.get("unattended_idle_minutes", 15)) * 60
            auto_hops_limit = int(tm.get("unattended_auto_hops", 6))

            for aid in updated_agent_ids:
                row = short_map.get(aid)
                if not row:
                    continue
                d_eff = int(row["delta_effective"] or 0)
                d_tot = int(row["delta_total"] or 0)
                d_out = int(row["delta_output"] or 0)
                ag = agent_by_id.get(aid) or self.db.get_agent(aid) or {}
                host = str(ag.get("host") or row.get("host") or "")
                sc = ag.get("short_code") or aid[:8]
                label = ag.get("display_name") or ag.get("alias") or ag.get("window_label") or aid

                # Check unattended condition: auto-chat hops >= N OR human idle >= M min (when Hub has human activity history)
                max_hops = self.db.get_agent_max_auto_hops(aid)
                is_auto_chat = max_hops >= auto_hops_limit
                is_human_idle = (
                    last_human_ts is not None and (now_epoch - last_human_ts) >= idle_sec_limit
                )
                is_unattended = is_auto_chat or is_human_idle

                # Rule A: Single-agent spike
                eff_lim = int(tm.get("agent_effective_10m", 300_000))
                tot_lim = int(tm.get("agent_total_10m", 15_000_000))
                hit_spike = d_eff >= eff_lim or d_tot >= tot_lim

                # Rule B: Unattended / auto-chat silent burn (more sensitive threshold)
                u_eff_lim = int(tm.get("unattended_effective_10m", 150_000))
                u_tot_lim = int(tm.get("unattended_total_10m", 6_000_000))
                hit_unattended = is_unattended and (d_eff >= u_eff_lim or d_tot >= u_tot_lim)

                if hit_spike:
                    metric = max(d_eff / max(1, eff_lim), d_tot / max(1, tot_lim))
                    if self._can_alert(aid, "agent_spike", metric, now_epoch, cooldown_sec):
                        self._mark_alerted(aid, "agent_spike", metric, now_epoch)
                        extra = f"，自动互聊已 {max_hops} 轮" if is_auto_chat else ""
                        title = f"AIHUB Token 暴增警告 ({host} #{sc})"
                        body = (
                            f"[{host}·{ag.get('tool','')}] {label} 近{win_min}分钟烧掉 "
                            f"有效新增 {format_tokens(d_eff)}（输出 {format_tokens(d_out)} / 含缓存 {format_tokens(d_tot)}）{extra}"
                        )
                        fired.append(
                            await self._fire_alert(
                                tm=tm,
                                rule_id="agent_spike",
                                title=title,
                                body=body,
                                agent_id=aid,
                                host=host,
                                delta_effective=d_eff,
                                delta_total=d_tot,
                                details={"agent_id": aid, "short_code": sc, "host": host, "window_minutes": win_min, "delta_effective": d_eff, "delta_total": d_tot, "delta_output": d_out, "auto_hops": max_hops},
                                now_epoch=now_epoch,
                            )
                        )
                elif hit_unattended:
                    metric = max(d_eff / max(1, u_eff_lim), d_tot / max(1, u_tot_lim))
                    if self._can_alert(aid, "unattended_burn", metric, now_epoch, cooldown_sec):
                        self._mark_alerted(aid, "unattended_burn", metric, now_epoch)
                        reason = f"AI自动互聊已达{max_hops}轮" if is_auto_chat else "无人值守后台持续消耗"
                        title = f"AIHUB 疑似莫名耗Token ({host} #{sc})"
                        body = (
                            f"{reason}：[{host}·{ag.get('tool','')}] {label} 近{win_min}分钟消耗 "
                            f"有效新增 {format_tokens(d_eff)}（输出 {format_tokens(d_out)} / 含缓存 {format_tokens(d_tot)}）"
                        )
                        fired.append(
                            await self._fire_alert(
                                tm=tm,
                                rule_id="unattended_burn",
                                title=title,
                                body=body,
                                agent_id=aid,
                                host=host,
                                delta_effective=d_eff,
                                delta_total=d_tot,
                                details={"agent_id": aid, "short_code": sc, "host": host, "window_minutes": win_min, "delta_effective": d_eff, "delta_total": d_tot, "delta_output": d_out, "auto_hops": max_hops, "reason": reason},
                                now_epoch=now_epoch,
                            )
                        )

            # Rule C: Global 1-hour total burn
            hour_rows = self.db.query_token_deltas(now_epoch - 3600)
            g_eff = sum(int(r["delta_effective"] or 0) for r in hour_rows)
            g_tot = sum(int(r["delta_total"] or 0) for r in hour_rows)
            g_out = sum(int(r["delta_output"] or 0) for r in hour_rows)
            g_eff_lim = int(tm.get("global_effective_1h", 1_500_000))
            g_tot_lim = int(tm.get("global_total_1h", 60_000_000))
            if g_eff >= g_eff_lim or g_tot >= g_tot_lim:
                metric = max(g_eff / max(1, g_eff_lim), g_tot / max(1, g_tot_lim))
                if self._can_alert("GLOBAL", "global_hourly", metric, now_epoch, cooldown_sec):
                    self._mark_alerted("GLOBAL", "global_hourly", metric, now_epoch)
                    top = sorted(
                        hour_rows, key=lambda r: int(r["delta_effective"] or 0), reverse=True
                    )[:2]
                    top_desc = "、".join(
                        f"{r['host']}·{r['tool']}({format_tokens(int(r['delta_effective'] or 0))})"
                        for r in top
                        if int(r["delta_effective"] or 0) > 0
                    )
                    title = "AIHUB 全设备小时耗Token超额"
                    body = (
                        f"近1小时总计 有效新增 {format_tokens(g_eff)}（输出 {format_tokens(g_out)} / 含缓存 {format_tokens(g_tot)}）"
                        + (f"，主力消耗：{top_desc}" if top_desc else "")
                    )
                    fired.append(
                        await self._fire_alert(
                            tm=tm,
                            rule_id="global_hourly",
                            title=title,
                            body=body,
                            delta_effective=g_eff,
                            delta_total=g_tot,
                            details={"global_effective_1h": g_eff, "global_total_1h": g_tot, "global_output_1h": g_out},
                            now_epoch=now_epoch,
                        )
                    )

        # Rule D: Account rate-limit % milestones (e.g. Codex 80% / 90% / 95%)
        milestones = sorted(int(x) for x in (tm.get("rate_limit_pcts") or [80, 90, 95]))
        for ag, pct in quota_checks:
            host = str(ag.get("host") or "")
            tool = str(ag.get("tool") or "")
            # Reset lower milestones if usage dropped back below 50% (new billing/weekly window)
            if pct < 50:
                for m in milestones:
                    self._quota_alerted.pop((host, tool, m), None)
                continue
            crossed = [m for m in milestones if pct >= m]
            if not crossed:
                continue
            highest = max(crossed)
            key = (host, tool, highest)
            last_ts = self._quota_alerted.get(key)
            if last_ts is None or (now_epoch - last_ts) >= 6 * 3600:
                # Mark all crossed milestones so we only alert the highest crossed one
                for m in crossed:
                    self._quota_alerted[(host, tool, m)] = now_epoch
                title = f"AIHUB {tool} 周期额度已用 {pct:.0f}%"
                body = f"{host} 上 {tool} 账号周期配额已达 {pct:.1f}%（预警线 {highest}%），请注意余量。"
                fired.append(
                    await self._fire_alert(
                        tm=tm,
                        rule_id=f"rate_limit_{highest}",
                        title=title,
                        body=body,
                        agent_id=str(ag.get("id") or ""),
                        host=host,
                        details={"host": host, "tool": tool, "used_percent": pct, "milestone": highest},
                        now_epoch=now_epoch,
                    )
                )

        return fired

    def get_summary(self, now_epoch: Optional[float] = None) -> Dict[str, Any]:
        now = float(now_epoch if now_epoch is not None else time.time())
        settings = self.db.get_settings()
        tm = settings["token_monitor"]
        win_min = int(tm.get("window_minutes", 10))
        short_rows = self.db.query_token_deltas(now - win_min * 60)
        hour_rows = self.db.query_token_deltas(now - 3600)

        by_agent: Dict[str, Dict[str, Any]] = {}
        for r in hour_rows:
            aid = r["agent_id"]
            by_agent[aid] = {
                "agent_id": aid,
                "host": r["host"],
                "tool": r["tool"],
                "delta_effective_10m": 0,
                "delta_total_10m": 0,
                "delta_output_10m": 0,
                "delta_effective_1h": int(r["delta_effective"] or 0),
                "delta_total_1h": int(r["delta_total"] or 0),
                "delta_output_1h": int(r["delta_output"] or 0),
                "latest_total": int(r["latest_total"] or 0),
                "latest_effective": int(r["latest_effective"] or 0),
                "latest_output": int(r["latest_output"] or 0),
            }
        for r in short_rows:
            aid = r["agent_id"]
            item = by_agent.setdefault(
                aid,
                {
                    "agent_id": aid,
                    "host": r["host"],
                    "tool": r["tool"],
                    "delta_effective_1h": 0,
                    "delta_total_1h": 0,
                    "delta_output_1h": 0,
                    "latest_total": int(r["latest_total"] or 0),
                    "latest_effective": int(r["latest_effective"] or 0),
                    "latest_output": int(r["latest_output"] or 0),
                },
            )
            item["delta_effective_10m"] = int(r["delta_effective"] or 0)
            item["delta_total_10m"] = int(r["delta_total"] or 0)
            item["delta_output_10m"] = int(r["delta_output"] or 0)

        recent_alerts = self.db.list_token_alerts(limit=20)
        recent_active = [a for a in recent_alerts if (now - float(a.get("ts_epoch") or 0)) <= 1800]

        return {
            "enabled": bool(tm.get("enabled", True)),
            "window_minutes": win_min,
            "has_alert_channel": bool((tm.get("bark_url") or "").strip() or (tm.get("webhook_url") or "").strip()),
            "global": {
                "delta_effective_10m": sum(int(r["delta_effective"] or 0) for r in short_rows),
                "delta_total_10m": sum(int(r["delta_total"] or 0) for r in short_rows),
                "delta_output_10m": sum(int(r["delta_output"] or 0) for r in short_rows),
                "delta_effective_1h": sum(int(r["delta_effective"] or 0) for r in hour_rows),
                "delta_total_1h": sum(int(r["delta_total"] or 0) for r in hour_rows),
                "delta_output_1h": sum(int(r["delta_output"] or 0) for r in hour_rows),
            },
            "agents": by_agent,
            "recent_alerts": recent_alerts,
            "recent_alert_count": len(recent_active),
        }

    async def send_test_alert(self) -> Dict[str, Any]:
        tm = self.db.get_settings()["token_monitor"]
        title = "AIHUB Token 监控测试推送"
        body = "推送通道连通正常！如出现莫名超额 Token 消耗，你会第一时间在这里收到告警（不拦截正常协作）。"
        ok, channel, detail = await self.notifier(tm, title, body, {"test": True})
        alert = self.db.record_token_alert(
            rule_id="manual_test",
            title=title,
            body=body,
            channel=channel,
            delivery_ok=ok,
            delivery_detail=detail,
        )
        return {"ok": ok, "channel": channel, "detail": detail, "alert": alert}
