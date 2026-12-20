"""Real-time Token usage monitoring & anomalous burn alerting (Bark / Webhook) for AIHUB."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from .config import DEFAULT_MODEL_PRICING
from .db import HubDB, utc_now_iso


def format_tokens(n: int) -> str:
    val = int(n or 0)
    abs_v = abs(val)
    if abs_v >= 1_000_000:
        return f"{val / 1_000_000:.2f}M"
    if abs_v >= 1_000:
        return f"{val / 1_000:.1f}K"
    return str(val)


def _parse_iso_epoch(raw: Any) -> Optional[float]:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    try:
        if s.endswith("Z") or s.endswith("z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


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

        # Periodically prune samples older than retention_days (default 7 days)
        if now - self._last_prune >= 600:
            self._last_prune = now
            ret_days = max(1, int(tm.get("retention_days", 7)))
            self.db.prune_token_samples(now - ret_days * 86400)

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
        # Aggregate per (host, tool) and evaluate only the single freshest session reading
        # to avoid mixed old/new sessions clearing cooldown and spamming every sync cycle.
        if tm.get("rate_limit_enabled", True) and quota_checks:
            milestones = sorted(int(x) for x in (tm.get("rate_limit_pcts") or [80, 90, 95]))
            latest_by_acct: Dict[
                Tuple[str, str],
                Tuple[Tuple[int, float, int, int], Dict[str, Any], float, Optional[float]],
            ] = {}
            for idx, (ag, pct) in enumerate(quota_checks):
                host = str(ag.get("host") or "")
                tool = str(ag.get("tool") or "")
                meta = ag.get("meta") if isinstance(ag.get("meta"), dict) else {}
                updated_ts = _parse_iso_epoch(meta.get("updated_iso"))
                cand_key = (
                    1 if updated_ts is not None else 0,
                    updated_ts if updated_ts is not None else float("-inf"),
                    1 if str(ag.get("status") or "").lower() == "running" else 0,
                    -idx,
                )
                acct_key = (host, tool)
                prev_best = latest_by_acct.get(acct_key)
                if prev_best is None or cand_key > prev_best[0]:
                    latest_by_acct[acct_key] = (cand_key, ag, pct, updated_ts)

            for (host, tool), (_, ag, pct, updated_ts) in latest_by_acct.items():
                # Skip stale historical snapshots (> 1 hour old) when updated_iso is present
                if updated_ts is not None and (now_epoch - updated_ts) > 3600:
                    continue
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

    @staticmethod
    def _resolve_pricing(
        tm: Dict[str, Any], tool: str, model: str
    ) -> Tuple[str, Dict[str, float]]:
        pricing = tm.get("pricing") if isinstance(tm.get("pricing"), dict) else DEFAULT_MODEL_PRICING
        fallback = pricing.get("default") or DEFAULT_MODEL_PRICING["default"]
        haystack = f"{tool or ''} {model or ''}".lower()
        for key in sorted(pricing.keys(), key=len, reverse=True):
            if key == "default":
                continue
            if key in haystack:
                return key, pricing[key]
        return "default", fallback

    @staticmethod
    def _estimate_cost_usd(
        uncached_input: int, cached_input: int, output_tokens: int, rates: Dict[str, float]
    ) -> float:
        u = max(0, int(uncached_input))
        c = max(0, int(cached_input))
        o = max(0, int(output_tokens))
        return (
            u * float(rates.get("uncached_input", 2.5))
            + c * float(rates.get("cached_input", 0.25))
            + o * float(rates.get("output", 10.0))
        ) / 1_000_000.0

    def get_analytics(
        self,
        range_key: str = "1h",
        now_epoch: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Compute multi-window comparative token analytics, rollups, costs, and timeseries."""
        now = float(now_epoch if now_epoch is not None else time.time())
        settings = self.db.get_settings()
        tm = settings["token_monitor"]
        win_min = max(1, int(tm.get("window_minutes", 10)))
        fx_cny = float(tm.get("fx_cny", 7.2))

        rk = (range_key or "1h").strip().lower()
        if rk in ("short", "10m"):
            rk = "10m"
            window_seconds = win_min * 60
            bucket_seconds = 60
            range_label = f"近 {win_min} 分钟"
        elif rk == "24h":
            window_seconds = 86400
            bucket_seconds = 3600
            range_label = "近 24 小时"
        elif rk == "7d":
            window_seconds = 7 * 86400
            bucket_seconds = 6 * 3600
            range_label = "近 7 天"
        elif rk == "all":
            window_seconds = 0
            bucket_seconds = 3600
            range_label = "会话累计"
        else:
            rk = "1h"
            window_seconds = 3600
            bucket_seconds = 300
            range_label = "近 1 小时"

        all_agents = self.db.list_agents(include_archived=True)
        agent_by_id = {a["id"]: a for a in all_agents}
        proj_by_id = {p["id"]: p for p in self.db.list_projects()}

        raw_map: Dict[str, Dict[str, Any]] = {}
        if rk == "all":
            for r in self.db.query_token_all_time():
                aid = r["agent_id"]
                tot = max(int(r["latest_total"] or 0), int(r["sum_delta_total"] or 0))
                eff = max(int(r["latest_effective"] or 0), int(r["sum_delta_effective"] or 0))
                out_t = max(int(r["latest_output"] or 0), int(r["sum_delta_output"] or 0))
                raw_map[aid] = {
                    "agent_id": aid,
                    "host": r["host"] or "",
                    "tool": r["tool"] or "",
                    "total_tokens": tot,
                    "effective_tokens": eff,
                    "output_tokens": out_t,
                    "latest_total": int(r["latest_total"] or 0),
                    "latest_effective": int(r["latest_effective"] or 0),
                    "latest_output": int(r["latest_output"] or 0),
                    "rate_limit_used_pct": r.get("rate_limit_used_pct"),
                    "first_ts": float(r.get("first_ts") or now),
                    "latest_ts": float(r.get("latest_ts") or now),
                    "sample_count": int(r.get("sample_count") or 0),
                }
            # Also include currently known agents with token_usage metadata
            for a in all_agents:
                tu = (a.get("meta") or {}).get("token_usage")
                if not isinstance(tu, dict):
                    continue
                aid = a["id"]
                tot = int(tu.get("total_tokens") or 0)
                eff = int(tu.get("effective_tokens") or 0)
                out_t = int(tu.get("output_tokens") or 0)
                if tot <= 0 and eff <= 0:
                    continue
                cur = raw_map.get(aid)
                if cur is None:
                    raw_map[aid] = {
                        "agent_id": aid,
                        "host": a.get("host") or "",
                        "tool": a.get("tool") or "",
                        "total_tokens": tot,
                        "effective_tokens": eff,
                        "output_tokens": out_t,
                        "latest_total": tot,
                        "latest_effective": eff,
                        "latest_output": out_t,
                        "rate_limit_used_pct": tu.get("rate_limit_used_pct"),
                        "first_ts": now,
                        "latest_ts": now,
                        "sample_count": 0,
                    }
                else:
                    cur["total_tokens"] = max(cur["total_tokens"], tot)
                    cur["effective_tokens"] = max(cur["effective_tokens"], eff)
                    cur["output_tokens"] = max(cur["output_tokens"], out_t)
                    cur["latest_total"] = max(cur["latest_total"], tot)
                    cur["latest_effective"] = max(cur["latest_effective"], eff)
                    cur["latest_output"] = max(cur["latest_output"], out_t)
        else:
            since = now - window_seconds
            for r in self.db.query_token_deltas(since):
                aid = r["agent_id"]
                raw_map[aid] = {
                    "agent_id": aid,
                    "host": r["host"] or "",
                    "tool": r["tool"] or "",
                    "total_tokens": max(0, int(r["delta_total"] or 0)),
                    "effective_tokens": max(0, int(r["delta_effective"] or 0)),
                    "output_tokens": max(0, int(r["delta_output"] or 0)),
                    "latest_total": int(r["latest_total"] or 0),
                    "latest_effective": int(r["latest_effective"] or 0),
                    "latest_output": int(r["latest_output"] or 0),
                    "rate_limit_used_pct": r.get("rate_limit_used_pct"),
                    "first_ts": float(r.get("first_ts") or now),
                    "latest_ts": float(r.get("latest_ts") or now),
                    "sample_count": int(r.get("sample_count") or 0),
                }

        windows: List[Dict[str, Any]] = []
        for aid, r in raw_map.items():
            ag = agent_by_id.get(aid) or {}
            tu = (ag.get("meta") or {}).get("token_usage") or {}
            host = (ag.get("host") or r["host"] or "UNKNOWN").upper()
            tool = ag.get("tool") or r["tool"] or "AI"
            model = ag.get("model") or ""
            project_id = ag.get("project_id") or "general"
            proj_name = (proj_by_id.get(project_id) or {}).get("name") or project_id

            tot = max(0, int(r["total_tokens"]))
            eff = max(0, int(r["effective_tokens"]))
            out_t = max(0, int(r["output_tokens"]))
            if eff == 0 and out_t > 0:
                eff = out_t
            if tot < eff:
                tot = eff

            uncached_in = max(0, eff - out_t)
            cached_in = max(0, tot - eff)
            total_in = uncached_in + cached_in
            cache_hit_pct = round((cached_in / total_in) * 100.0, 1) if total_in > 0 else 0.0
            output_ratio_pct = round((out_t / eff) * 100.0, 1) if eff > 0 else 0.0

            if window_seconds > 0:
                rate_per_min = round(eff / (window_seconds / 60.0), 1)
            else:
                span_min = max(1.0, (r["latest_ts"] - r["first_ts"]) / 60.0)
                rate_per_min = round(eff / span_min, 1) if r["latest_ts"] > r["first_ts"] else 0.0

            tier, rates = self._resolve_pricing(tm, tool, model)
            est_usd = round(self._estimate_cost_usd(uncached_in, cached_in, out_t, rates), 4)
            est_cny = round(est_usd * fx_cny, 4)

            pct_live = tu.get("rate_limit_used_pct")
            if isinstance(pct_live, (int, float)):
                pct = pct_live
            else:
                latest_s = self.db.get_latest_token_sample(aid)
                pct = (
                    latest_s.get("rate_limit_used_pct")
                    if latest_s and isinstance(latest_s.get("rate_limit_used_pct"), (int, float))
                    else r.get("rate_limit_used_pct")
                )

            windows.append(
                {
                    "agent_id": aid,
                    "short_code": ag.get("short_code") or "",
                    "display_name": ag.get("display_name") or ag.get("alias") or aid,
                    "host": host,
                    "tool": tool,
                    "model": model,
                    "project_id": project_id,
                    "project_name": proj_name,
                    "status": ag.get("status") or "offline",
                    "effective_tokens": eff,
                    "uncached_input_tokens": uncached_in,
                    "cached_tokens": cached_in,
                    "output_tokens": out_t,
                    "total_tokens": tot,
                    "cache_hit_pct": cache_hit_pct,
                    "output_ratio_pct": output_ratio_pct,
                    "share_pct": 0.0,
                    "total_share_pct": 0.0,
                    "rate_per_min": rate_per_min,
                    "pricing_tier": tier,
                    "est_usd": est_usd,
                    "est_cny": est_cny,
                    "rate_limit_used_pct": round(float(pct), 1) if isinstance(pct, (int, float)) else None,
                    "latest_total": int(r["latest_total"]),
                    "latest_effective": int(r["latest_effective"]),
                    "latest_output": int(r["latest_output"]),
                    "latest_ts": r["latest_ts"],
                }
            )

        windows.sort(
            key=lambda x: (x["effective_tokens"], x["total_tokens"], x["latest_total"]),
            reverse=True,
        )

        g_eff = sum(w["effective_tokens"] for w in windows)
        g_uncached = sum(w["uncached_input_tokens"] for w in windows)
        g_cached = sum(w["cached_tokens"] for w in windows)
        g_out = sum(w["output_tokens"] for w in windows)
        g_tot = sum(w["total_tokens"] for w in windows)
        g_usd = round(sum(w["est_usd"] for w in windows), 4)
        g_cny = round(sum(w["est_cny"] for w in windows), 4)
        g_in = g_uncached + g_cached
        g_cache_hit = round((g_cached / g_in) * 100.0, 1) if g_in > 0 else 0.0
        g_rate = round(g_eff / (window_seconds / 60.0), 1) if window_seconds > 0 else round(sum(w["rate_per_min"] for w in windows), 1)

        for w in windows:
            w["share_pct"] = (
                round((w["effective_tokens"] / g_eff) * 100.0, 1)
                if g_eff > 0
                else (round((w["total_tokens"] / g_tot) * 100.0, 1) if g_tot > 0 else 0.0)
            )
            w["total_share_pct"] = (
                round((w["total_tokens"] / g_tot) * 100.0, 1) if g_tot > 0 else 0.0
            )

        def build_group(key_fn, label_fn) -> List[Dict[str, Any]]:
            acc: Dict[str, Dict[str, Any]] = {}
            for w in windows:
                k = key_fn(w)
                g = acc.setdefault(
                    k,
                    {
                        "key": k,
                        "label": label_fn(w),
                        "window_count": 0,
                        "effective_tokens": 0,
                        "uncached_input_tokens": 0,
                        "cached_tokens": 0,
                        "output_tokens": 0,
                        "total_tokens": 0,
                        "est_usd": 0.0,
                        "est_cny": 0.0,
                    },
                )
                g["window_count"] += 1
                g["effective_tokens"] += w["effective_tokens"]
                g["uncached_input_tokens"] += w["uncached_input_tokens"]
                g["cached_tokens"] += w["cached_tokens"]
                g["output_tokens"] += w["output_tokens"]
                g["total_tokens"] += w["total_tokens"]
                g["est_usd"] += w["est_usd"]
                g["est_cny"] += w["est_cny"]
            out = list(acc.values())
            for item in out:
                item["est_usd"] = round(item["est_usd"], 4)
                item["est_cny"] = round(item["est_cny"], 4)
                in_tot = item["uncached_input_tokens"] + item["cached_tokens"]
                item["cache_hit_pct"] = (
                    round((item["cached_tokens"] / in_tot) * 100.0, 1) if in_tot > 0 else 0.0
                )
                item["share_pct"] = (
                    round((item["effective_tokens"] / g_eff) * 100.0, 1)
                    if g_eff > 0
                    else (round((item["total_tokens"] / g_tot) * 100.0, 1) if g_tot > 0 else 0.0)
                )
            out.sort(key=lambda x: (x["effective_tokens"], x["total_tokens"]), reverse=True)
            return out

        by_host = build_group(lambda w: w["host"], lambda w: w["host"])
        by_tool = build_group(lambda w: w["tool"], lambda w: w["tool"])
        by_project = build_group(lambda w: w["project_id"], lambda w: w["project_name"])

        # Continuous timeseries buckets (for "all", show last 24h hourly trend)
        ts_span = window_seconds if window_seconds > 0 else 86400
        ts_since = now - ts_span
        raw_ts = self.db.query_token_timeseries(ts_since, bucket_seconds)
        ts_map = {int(r["bucket_epoch"]): r for r in raw_ts}
        start_b = int(ts_since // bucket_seconds) * bucket_seconds
        end_b = int(now // bucket_seconds) * bucket_seconds
        timeseries: List[Dict[str, Any]] = []
        b = start_b
        while b <= end_b:
            row = ts_map.get(b)
            dt = datetime.fromtimestamp(b)
            lbl = dt.strftime("%m-%d %H:00") if rk == "7d" else dt.strftime("%H:%M")
            d_eff = max(0, int((row or {}).get("delta_effective") or 0))
            d_tot = max(d_eff, int((row or {}).get("delta_total") or 0))
            d_out = max(0, int((row or {}).get("delta_output") or 0))
            timeseries.append(
                {
                    "bucket_epoch": b,
                    "label": lbl,
                    "effective_tokens": d_eff,
                    "output_tokens": d_out,
                    "cached_tokens": max(0, d_tot - d_eff),
                    "total_tokens": d_tot,
                    "active_agents": int((row or {}).get("active_agents") or 0),
                }
            )
            b += bucket_seconds

        # Also report cumulative count so UI can offer quick switch to "all" when timed window is quiet
        has_all_time_data = bool(
            g_tot > 0
            or any(w["latest_total"] > 0 for w in windows)
            or any(((a.get("meta") or {}).get("token_usage") or {}).get("total_tokens", 0) > 0 for a in all_agents)
        )

        return {
            "range": rk,
            "range_label": range_label,
            "window_minutes": win_min,
            "retention_days": int(tm.get("retention_days", 7)),
            "generated_at": utc_now_iso(),
            "fx_cny": fx_cny,
            "pricing": tm.get("pricing") or DEFAULT_MODEL_PRICING,
            "daily_digest_enabled": bool(tm.get("daily_digest_enabled", False)),
            "daily_digest_hour": int(tm.get("daily_digest_hour", 22)),
            "last_digest_date": tm.get("last_digest_date") or "",
            "has_all_time_data": has_all_time_data,
            "global": {
                "window_count": len(windows),
                "active_window_count": sum(1 for w in windows if w["effective_tokens"] > 0 or w["total_tokens"] > 0),
                "effective_tokens": g_eff,
                "uncached_input_tokens": g_uncached,
                "cached_tokens": g_cached,
                "output_tokens": g_out,
                "total_tokens": g_tot,
                "cache_hit_pct": g_cache_hit,
                "rate_per_min": g_rate,
                "est_usd": g_usd,
                "est_cny": g_cny,
                "top_window": windows[0] if windows else None,
            },
            "windows": windows,
            "by_host": by_host,
            "by_tool": by_tool,
            "by_project": by_project,
            "timeseries": timeseries,
            "recent_alerts": self.db.list_token_alerts(limit=20),
        }

    def export_analytics_csv(
        self, range_key: str = "24h", now_epoch: Optional[float] = None
    ) -> Tuple[str, bytes]:
        data = self.get_analytics(range_key=range_key, now_epoch=now_epoch)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "时间范围",
                "短号",
                "窗口名称",
                "设备",
                "AI工具",
                "模型",
                "项目",
                "有效新增Token",
                "非缓存输入Token",
                "输出Token",
                "缓存读取Token",
                "缓存命中率(%)",
                "总吞吐Token",
                "占全局比例(%)",
                "消耗速率(/分钟)",
                "估算费用(USD)",
                "估算费用(CNY)",
                "账号周期配额(%)",
            ]
        )
        for w in data["windows"]:
            writer.writerow(
                [
                    data["range_label"],
                    w["short_code"] or w["agent_id"],
                    w["display_name"],
                    w["host"],
                    w["tool"],
                    w["model"],
                    w["project_name"],
                    w["effective_tokens"],
                    w["uncached_input_tokens"],
                    w["output_tokens"],
                    w["cached_tokens"],
                    w["cache_hit_pct"],
                    w["total_tokens"],
                    w["share_pct"],
                    w["rate_per_min"],
                    f"{w['est_usd']:.4f}",
                    f"{w['est_cny']:.4f}",
                    "" if w["rate_limit_used_pct"] is None else w["rate_limit_used_pct"],
                ]
            )
        fname = f"aihub-token-analytics-{data['range']}.csv"
        return fname, ("\ufeff" + buf.getvalue()).encode("utf-8")

    async def send_daily_digest(
        self, now_epoch: Optional[float] = None, manual: bool = False
    ) -> Dict[str, Any]:
        now = float(now_epoch if now_epoch is not None else time.time())
        tm = self.db.get_settings()["token_monitor"]
        analytics = self.get_analytics(range_key="24h", now_epoch=now)
        g = analytics["global"]
        top_windows = [w for w in analytics["windows"] if w["effective_tokens"] > 0 or w["total_tokens"] > 0][:3]
        top_text = "、".join(
            f"#{w['short_code'] or w['agent_id']}({w['display_name'][:12]} {format_tokens(w['effective_tokens'])}, {w['share_pct']}%)"
            for w in top_windows
        )
        quotas = [
            (w["host"], w["tool"], w["rate_limit_used_pct"])
            for w in analytics["windows"]
            if isinstance(w.get("rate_limit_used_pct"), (int, float))
        ]
        quota_str = ""
        if quotas:
            top_q = max(quotas, key=lambda x: x[2])
            quota_str = f"；{top_q[0]} {top_q[1]} 周期配额已用 {top_q[2]:.0f}%"

        title = "AIHUB 今日 Token 用量日报"
        if g["effective_tokens"] == 0 and g["total_tokens"] == 0:
            body = f"近 24 小时全设备无新增 Token 消耗（活跃窗口 {g['window_count']} 个）{quota_str}。"
        else:
            body = (
                f"近 24h 有效新增 {format_tokens(g['effective_tokens'])}（输出 {format_tokens(g['output_tokens'])}，"
                f"缓存命中 {g['cache_hit_pct']}%，等效约 ${g['est_usd']:.2f} / ¥{g['est_cny']:.1f}）"
                + (f"；主力：{top_text}" if top_text else "")
                + quota_str
            )

        ok, channel, detail = await self.notifier(
            tm,
            title,
            body,
            {
                "type": "daily_digest",
                "manual": manual,
                "range": "24h",
                "global": g,
            },
        )
        alert = self.db.record_token_alert(
            rule_id="daily_digest_manual" if manual else "daily_digest",
            title=title,
            body=body,
            delta_effective=g["effective_tokens"],
            delta_total=g["total_tokens"],
            channel=channel,
            delivery_ok=ok,
            delivery_detail=detail,
            ts_epoch=now,
        )
        return {"ok": ok, "channel": channel, "detail": detail, "title": title, "body": body, "alert": alert}

    async def maybe_send_daily_digest(
        self, now_epoch: Optional[float] = None
    ) -> Optional[Dict[str, Any]]:
        now = float(now_epoch if now_epoch is not None else time.time())
        settings = self.db.get_settings()
        tm = settings["token_monitor"]
        if not tm.get("enabled", True) or not tm.get("daily_digest_enabled", False):
            return None
        local_dt = datetime.fromtimestamp(now)
        today_str = local_dt.strftime("%Y-%m-%d")
        if (tm.get("last_digest_date") or "") == today_str:
            return None
        target_hour = int(tm.get("daily_digest_hour", 22))
        if local_dt.hour < target_hour:
            return None
        # Mark date before/after send to prevent duplicate retries every minute
        self.db.update_settings({"token_monitor": {"last_digest_date": today_str}})
        return await self.send_daily_digest(now_epoch=now, manual=False)
