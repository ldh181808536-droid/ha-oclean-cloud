"""Data update coordinator for the Oclean Cloud integration."""

from __future__ import annotations

import json
import logging
import random
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import OcleanApi, OcleanApiError, OcleanAuthError, window_for_records
from .const import (
    BRUSH_HEAD_LIFE_DAYS,
    CONF_ACCESS_TOKEN,
    CONF_AUTO_CHECK_IN,
    CONF_AUTO_CLAIM_TASKS,
    CONF_DEVICE_MAC,
    CONF_GROUP_ID,
    CONF_REFRESH_TOKEN,
    DEFAULT_AUTO_CHECK_IN,
    DEFAULT_AUTO_CLAIM_TASKS,
    DOMAIN,
    EVENT_BRUSH_RECORD,
    EVENT_CHECK_IN,
    EVENT_TASK_CLAIM,
    POINTS_EXPIRING_DAYS,
    POLL_MAX_SECONDS,
    POLL_MIN_SECONDS,
)

TASK_STATE_TEXT = {0: "已领取", 1: "领取", 2: "去完成", 3: "未完成", 4: ""}
POINTS_EXPIRING_NOTIFICATION_ID = "oclean_points_expiring"

_LOGGER = logging.getLogger(__name__)


def parse_record_date(value: str | None) -> datetime | None:
    """Parse the 'yyyy-MM-dd HH:mm:ss' timestamps used by the Oclean API."""
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            naive = datetime.strptime(value, fmt)
            return naive.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
        except ValueError:
            continue
    return None


def parse_time12(value: str | None) -> dict[str, Any]:
    """Split the ``time12`` field into per-zone dwell time and coverage share.

    ``time12`` is a ``#`` separated list holding the seconds spent on each brush
    zone (the values add up to ``timeLong``). X Pro 20 records 12 zones.
    """
    if not value:
        return {}
    raw = [item for item in str(value).split("#") if item.strip() != ""]
    try:
        seconds = [max(int(float(item)), 0) for item in raw]
    except (TypeError, ValueError):
        return {}
    while len(seconds) > 12 and seconds[0] == 0:
        seconds = seconds[1:]
    if not seconds:
        return {}
    total = sum(seconds)
    shares = [round(s * 100 / total) if total else 0 for s in seconds]
    covered = sum(1 for s in seconds if s > 0)
    missed = [i + 1 for i, s in enumerate(seconds) if s == 0]
    return {
        "zones": seconds,
        "zone_shares": shares,
        "zone_total": len(seconds),
        "zone_covered": covered,
        "zone_missed": missed,
        "zone_seconds_text": "/".join(str(s) for s in seconds),
        "zone_share_text": "/".join(f"{s}%" for s in shares),
    }


def parse_points_summary(
    points_data: dict[str, Any] | None, today: date
) -> dict[str, Any]:
    """Extract today's task rewards and check-in points from GetPointDetails.

    The mobile app's point ledger groups entries by date and describes each
    change (for example ``每日刷牙`` +30 and ``每日签到`` +50).  Reading that
    ledger keeps the card accurate even after Home Assistant restarts.
    """
    groups = ((points_data or {}).get("details") or {}).get("items") or []
    entries: list[dict[str, Any]] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        group_date = str(group.get("date") or "")
        for item in group.get("details") or []:
            if not isinstance(item, dict):
                continue
            title = str(item.get("describe") or "").strip()
            timestamp = str(item.get("date") or "")
            entry_date = group_date or (timestamp.split(" ")[0] if timestamp else "")
            try:
                increased = max(int(float(item.get("increased") or 0)), 0)
            except (TypeError, ValueError):
                increased = 0
            try:
                reduced = max(int(float(item.get("reduced") or 0)), 0)
            except (TypeError, ValueError):
                reduced = 0
            is_checkin = "签到" in title or "补签" in title
            entries.append(
                {
                    "date": entry_date,
                    "title": title,
                    "time": timestamp.split(" ")[-1] if " " in timestamp else timestamp,
                    "timestamp": timestamp,
                    "points": increased,
                    "reduced": reduced,
                    "exhibition": item.get("exhibition")
                    or (f"+{increased}" if increased else f"-{reduced}"),
                    "is_checkin": is_checkin,
                }
            )

    today_iso = today.isoformat()
    today_entries = [
        entry
        for entry in entries
        if entry["date"] == today_iso and entry["points"] > 0
    ]
    task_entries = [entry for entry in today_entries if not entry["is_checkin"]]
    checkin_entries = [entry for entry in today_entries if entry["is_checkin"]]
    checkin_rewards = sorted(
        (entry for entry in entries if entry["is_checkin"] and entry["points"] > 0),
        key=lambda entry: entry["timestamp"],
        reverse=True,
    )
    return {
        "today_date": today_iso,
        "today_task_items": [
            {
                "title": entry["title"],
                "points": entry["points"],
                "time": entry["time"],
                "timestamp": entry["timestamp"],
            }
            for entry in task_entries
        ],
        "today_task_count": len(task_entries),
        "today_task_points": sum(entry["points"] for entry in task_entries),
        "today_checkin_points": sum(entry["points"] for entry in checkin_entries),
        "today_points_total": sum(entry["points"] for entry in today_entries),
        "last_checkin_points": (
            checkin_rewards[0]["points"] if checkin_rewards else None
        ),
    }


class OcleanCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll the Oclean cloud for brush statistics."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: OcleanApi) -> None:
        self.entry = entry
        self.api = api
        self.group_id: str = entry.data[CONF_GROUP_ID]
        self.device_mac: str = entry.data[CONF_DEVICE_MAC]
        self._seen_ids: set[str] = set()
        self._first_refresh_done = False
        # 每日签到状态：记录上次尝试日期与失败重试时间，避免轮询时反复打接口
        self._checkin_attempt_date: date | None = None
        self._checkin_retry_after: datetime | None = None
        self.last_checkin_result: dict[str, Any] | None = None
        self.last_checkin_time: datetime | None = None
        self.last_checkin_error: str | None = None
        # 积分任务自动领取状态：记录已领取成功的任务和失败重试时间
        self._claim_attempt_date: date | None = None
        self._claim_succeeded_today: set[str] = set()
        self._claim_failed_until: dict[str, datetime] = {}
        self.last_claim_results: list[dict[str, Any]] = []
        self.last_claim_time: datetime | None = None
        self.last_claim_error: str | None = None
        # 过期积分提醒：只有内容变化时才更新持久化通知
        self._due_notify_signature: str | None = None
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=self._next_poll_interval(),
        )

    @staticmethod
    def _next_poll_interval() -> timedelta:
        """1~2 小时之间随机取一个轮询间隔。"""
        return timedelta(seconds=random.randint(POLL_MIN_SECONDS, POLL_MAX_SECONDS))

    async def _persist_tokens(self) -> None:
        new_data = dict(self.entry.data)
        if new_data.get(CONF_ACCESS_TOKEN) != self.api.access_token:
            new_data[CONF_ACCESS_TOKEN] = self.api.access_token
            new_data[CONF_REFRESH_TOKEN] = self.api.refresh_token
            self.hass.config_entries.async_update_entry(self.entry, data=new_data)

    @property
    def auto_check_in(self) -> bool:
        return bool(self.entry.options.get(CONF_AUTO_CHECK_IN, DEFAULT_AUTO_CHECK_IN))

    @property
    def auto_claim_tasks(self) -> bool:
        return bool(
            self.entry.options.get(CONF_AUTO_CLAIM_TASKS, DEFAULT_AUTO_CLAIM_TASKS)
        )

    @staticmethod
    def _normalize_task(task: dict[str, Any]) -> dict[str, Any]:
        try:
            state = int(task.get("state"))
        except (TypeError, ValueError):
            state = -1
        try:
            reward = int(float(task.get("rewardNum") or 0))
        except (TypeError, ValueError):
            reward = 0
        return {
            "id": str(task.get("id") or ""),
            "title": task.get("title"),
            "subtitle": task.get("subTitle"),
            "description": task.get("describe"),
            "reward": reward,
            "state": state,
            "state_text": TASK_STATE_TEXT.get(state, str(task.get("state"))),
            "claimable": state == 1,
            "rule_type": task.get("ruleType"),
            "link": task.get("link"),
            "jump_flag": task.get("jumpFlag"),
            "icon": task.get("icon"),
            "atday": task.get("atday"),
            "total_day": task.get("totalDay"),
        }

    async def _async_claim_tasks(
        self, tasks: list[dict[str, Any]], force: bool = False
    ) -> list[dict[str, Any]]:
        """领取所有 state==1（可领取）的任务奖励。"""
        today = date.today()
        if self._claim_attempt_date != today:
            self._claim_attempt_date = today
            self._claim_succeeded_today = set()
            self._claim_failed_until = {}
        claimed: list[dict[str, Any]] = []
        for raw in tasks:
            if not isinstance(raw, dict) or not raw.get("id"):
                continue
            try:
                state = int(raw.get("state"))
            except (TypeError, ValueError):
                state = -1
            if state != 1:
                continue
            task_id = str(raw.get("id"))
            if task_id in self._claim_succeeded_today:
                continue
            failed_until = self._claim_failed_until.get(task_id)
            if not force and failed_until is not None and dt_util.utcnow() < failed_until:
                continue
            try:
                result = await self.api.async_claim_task(task_id)
            except OcleanAuthError:
                raise
            except OcleanApiError as err:
                self.last_claim_error = f"{raw.get('title') or task_id}: {err}"
                self._claim_failed_until[task_id] = dt_util.utcnow() + timedelta(hours=1)
                _LOGGER.warning("Oclean 领取任务积分失败 %s: %s", task_id, err)
                continue
            self._claim_failed_until.pop(task_id, None)
            self._claim_succeeded_today.add(task_id)
            self.last_claim_error = None
            self.last_claim_time = dt_util.now()
            record = {
                "task_id": task_id,
                "title": raw.get("title"),
                "reward": raw.get("rewardNum"),
                "text": (result or {}).get("text"),
                "time": self.last_claim_time.isoformat(),
            }
            self.last_claim_results = ([record] + self.last_claim_results)[:10]
            claimed.append(record)
            _LOGGER.info("Oclean 任务领取成功: %s (%s)", raw.get("title"), record)
            self.hass.bus.async_fire(
                EVENT_TASK_CLAIM,
                {
                    "entry_id": self.entry.entry_id,
                    "task_id": task_id,
                    "title": raw.get("title"),
                    "reward": raw.get("rewardNum"),
                    "text": record["text"],
                },
            )
        return claimed

    async def async_trigger_claim_tasks(self) -> int:
        """按钮调用：立即检查并领取所有可领取任务，返回成功领取数量。"""
        try:
            tasks = await self.api.async_get_task_list()
        except OcleanApiError as err:
            self.last_claim_error = str(err)
            raise
        claimed = await self._async_claim_tasks(tasks, force=True)
        await self.async_refresh()
        return len(claimed)

    async def _async_update_expiring_notification(
        self, due_items: list[dict[str, Any]], total: int
    ) -> None:
        """有积分即将过期时在 HA 里发一条持久化提示，内容不变则不重复更新。"""
        signature = json.dumps(due_items, ensure_ascii=False, sort_keys=True)
        if signature == self._due_notify_signature:
            return
        self._due_notify_signature = signature
        from homeassistant.components import persistent_notification as pn

        if not due_items or total <= 0:
            pn.async_dismiss(self.hass, POINTS_EXPIRING_NOTIFICATION_ID)
            return
        lines = []
        for item in due_items:
            when = item.get("expiration_date") or item.get("expiration_time") or "未知日期"
            line = f"- {when} 过期 {item.get('points', 0)} 分"
            if item.get("days_left") is not None:
                line += f"（还剩 {item['days_left']} 天）"
            lines.append(line)
        message = (
            "欧可林积分快过期了，记得尽快使用：\n"
            + "\n".join(lines)
            + f"\n\n合计 {total} 分将在 {POINTS_EXPIRING_DAYS} 天内过期。"
        )
        pn.async_create(
            self.hass,
            message,
            title="欧可林积分即将过期",
            notification_id=POINTS_EXPIRING_NOTIFICATION_ID,
        )

    def _should_attempt_checkin(self) -> bool:
        today = date.today()
        if self._checkin_attempt_date != today:
            return True
        return (
            self._checkin_retry_after is not None
            and dt_util.utcnow() >= self._checkin_retry_after
        )

    async def _async_do_checkin(self, check_info: dict[str, Any]) -> dict[str, Any]:
        """调用签到接口，并在成功后回读一次签到日历。"""
        self._checkin_attempt_date = date.today()
        which_day = check_info.get("dateNowIndex")
        if which_day is None:
            which_day = dt_util.now().weekday()
        try:
            result = await self.api.async_check_in(int(which_day))
        except OcleanAuthError:
            raise
        except OcleanApiError as err:
            self.last_checkin_error = str(err)
            self._checkin_retry_after = dt_util.utcnow() + timedelta(hours=1)
            _LOGGER.warning("Oclean 签到失败: %s", err)
            return check_info
        self.last_checkin_error = None
        self._checkin_retry_after = None
        self.last_checkin_result = result or {}
        self.last_checkin_time = dt_util.now()
        _LOGGER.info("Oclean 签到成功: %s", self.last_checkin_result)
        self.hass.bus.async_fire(
            EVENT_CHECK_IN,
            {
                "entry_id": self.entry.entry_id,
                "which_day": int(which_day),
                "get_points": self.last_checkin_result.get("getPoints"),
                "extra_points": self.last_checkin_result.get("extraPoints"),
                "continue_days": self.last_checkin_result.get("continueDays"),
                "signed": self.last_checkin_result.get("signed"),
                "copywriting": self.last_checkin_result.get("copywriting"),
            },
        )
        try:
            fresh = await self.api.async_get_check_info()
            if fresh:
                check_info = fresh
        except OcleanApiError as err:
            _LOGGER.debug("签到后回读 GetCheckInfo 失败: %s", err)
        return check_info

    async def async_trigger_check_in(self) -> bool:
        """按钮/服务调用：立即签到；今天已签则跳过并返回 False。"""
        check_info = await self.api.async_get_check_info()
        if check_info.get("isTodayCheckIn"):
            self.last_checkin_error = None
            await self.async_refresh()
            return False
        await self._async_do_checkin(check_info)
        await self.async_refresh()
        return self.last_checkin_error is None

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            begin, end = window_for_records(7)
            records = await self.api.async_get_brush_data(self.group_id, begin, end)
            head = await self.api.async_get_brush_head(self.device_mac)
            family = await self.api.async_get_family_space()
            await self._persist_tokens()
        except OcleanAuthError as err:
            raise UpdateFailed(f"Oclean 授权失效: {err}") from err
        except OcleanApiError as err:
            raise UpdateFailed(str(err)) from err

        # 签到日历与积分余额：失败不影响刷牙数据
        check_info: dict[str, Any] = {}
        user_points = None
        points_data: dict[str, Any] = {}
        points_error: str | None = None
        try:
            check_info = await self.api.async_get_check_info() or {}
        except OcleanAuthError as err:
            raise UpdateFailed(f"Oclean 授权失效: {err}") from err
        except OcleanApiError as err:
            _LOGGER.debug("Oclean GetCheckInfo 失败: %s", err)
        try:
            points_data = await self.api.async_get_point_details() or {}
            user_points = points_data.get("userPoints")
        except OcleanApiError as err:
            points_error = str(err)
            _LOGGER.debug("Oclean GetPointDetails 失败: %s", err)

        # 自动签到：当天还没签就调用签到接口
        if (
            check_info
            and not check_info.get("isTodayCheckIn")
            and self.auto_check_in
            and self._should_attempt_checkin()
        ):
            check_info = await self._async_do_checkin(check_info)
            if self.last_checkin_error is None:
                try:
                    points_data = await self.api.async_get_point_details() or {}
                    user_points = points_data.get("userPoints")
                    points_error = None
                except OcleanApiError as err:
                    points_error = str(err)
                    _LOGGER.debug("签到后回读 GetPointDetails 失败: %s", err)

        # 积分任务：拉取任务列表，自动领取所有可领取（state==1）的任务
        tasks_raw: list[dict[str, Any]] = []
        try:
            tasks_raw = await self.api.async_get_task_list()
        except OcleanAuthError as err:
            raise UpdateFailed(f"Oclean 授权失效: {err}") from err
        except OcleanApiError as err:
            _LOGGER.debug("Oclean GetTaskList 失败: %s", err)

        if tasks_raw and self.auto_claim_tasks:
            claimed = await self._async_claim_tasks(tasks_raw)
            if claimed:
                try:
                    tasks_raw = await self.api.async_get_task_list()
                except OcleanApiError as err:
                    _LOGGER.debug("领取后回读 GetTaskList 失败: %s", err)
                try:
                    points_data = await self.api.async_get_point_details() or {}
                    user_points = points_data.get("userPoints")
                    points_error = None
                except OcleanApiError as err:
                    points_error = str(err)
                    _LOGGER.debug("领取后回读 GetPointDetails 失败: %s", err)

        tasks = [self._normalize_task(t) for t in tasks_raw]
        claimable_tasks = [t for t in tasks if t["claimable"]]

        # 即将过期积分（App 用 days=7）
        due_raw: dict[str, Any] = {}
        try:
            due_raw = await self.api.async_get_be_due_points(POINTS_EXPIRING_DAYS) or {}
        except OcleanAuthError as err:
            raise UpdateFailed(f"Oclean 授权失效: {err}") from err
        except OcleanApiError as err:
            _LOGGER.debug("Oclean GetBeDuePoints 失败: %s", err)
        due_items: list[dict[str, Any]] = []
        for item in due_raw.get("items") or []:
            if not isinstance(item, dict):
                continue
            exp_raw = item.get("expirationTime")
            exp_dt = parse_record_date(exp_raw)
            try:
                pts = int(float(item.get("points") or 0))
            except (TypeError, ValueError):
                pts = 0
            due_items.append(
                {
                    "expiration_time": exp_raw,
                    "expiration_date": exp_dt.date().isoformat() if exp_dt else None,
                    "points": pts,
                    "days_left": (exp_dt.date() - date.today()).days if exp_dt else None,
                }
            )
        due_items.sort(key=lambda x: (x.get("expiration_time") or "9999"))
        points_expiring_total = sum(item["points"] for item in due_items)
        nearest_due = due_items[0] if due_items else None
        nearest_due_dt = (
            parse_record_date(nearest_due.get("expiration_time")) if nearest_due else None
        )
        await self._async_update_expiring_notification(due_items, points_expiring_total)

        records = [r for r in records if r.get("date")]
        records.sort(key=lambda r: r.get("date") or "", reverse=True)

        last = records[0] if records else {}
        last_dt = parse_record_date(last.get("date"))
        today = date.today()

        today_records = [
            r for r in records if (parse_record_date(r.get("date")) or datetime.min).date() == today
        ]
        week_scores = [float(r.get("score") or 0) for r in records if r.get("score") is not None]
        week_avg = round(sum(week_scores) / len(week_scores), 1) if week_scores else 0.0

        # averages from the family space payload when available
        group_avg = None
        group_trend: list[int] = []
        for member in (family or {}).get("family") or []:
            for gdata in member.get("familyData") or []:
                if str(gdata.get("groupId")) == str(self.group_id):
                    group_avg = gdata.get("sevenAverAge")
                    group_trend = gdata.get("servenClean") or []

        days_used = int(head.get("timesDay") or 0)
        uses = int(head.get("timesNum") or 0)

        data: dict[str, Any] = {
            "last_brush": last_dt,
            "last_score": float(last.get("score") or 0) if last else None,
            "last_clean": float(last.get("clean") or 0) if last else None,
            "last_duration": round(float(last.get("timeLong") or 0) / 60, 1) if last else None,
            "last_scheme_type": last.get("schemeType"),
            "last_amorpm": last.get("amorpm"),
            "last_valid": bool(last.get("isValid")),
            "last_time12": last.get("time12"),
            "last_pressure12": last.get("pressure12"),
            "last_record_id": last.get("id"),
            "device_mac": last.get("deviceMac") or self.device_mac,
            "device_name": last.get("deviceName"),
            "type_name": last.get("typeName"),
            "today_count": len(today_records),
            "today_seconds": int(sum(float(r.get("timeLong") or 0) for r in today_records)),
            "week_avg": week_avg,
            "week_count": len(records),
            "group_seven_avg": group_avg,
            "group_seven_trend": group_trend,
            "brush_head_days_used": days_used,
            "brush_head_uses": uses,
            "brush_head_replace_count": int(head.get("insteadCount") or 0),
            "brush_head_days_left": max(BRUSH_HEAD_LIFE_DAYS - days_used, 0),
            "records": records[:30],
        }

        points_summary = parse_points_summary(points_data, date.today())

        check_calendar = (check_info or {}).get("checkInInfos") or []
        calendar = [
            {"date": r.get("date"), "checked": bool(r.get("isChecked"))}
            for r in check_calendar
            if isinstance(r, dict)
        ]
        data.update(
            {
                "checkin_today": bool((check_info or {}).get("isTodayCheckIn")),
                "checkin_streak": (check_info or {}).get("counterCheckIn"),
                "checkin_days": sum(1 for r in calendar if r["checked"]),
                "checkin_cycle_days": (check_info or {}).get("counterCheckInDays"),
                "checkin_max_days": (check_info or {}).get("maxCounterCheckIn"),
                "checkin_can_get_points": (check_info or {}).get("canGetPoints"),
                "checkin_spend_points": (check_info or {}).get("spendPoints"),
                "checkin_cycle_points": (check_info or {}).get("counterCheckInPoints"),
                "checkin_date_now": (check_info or {}).get("dateNow"),
                "checkin_calendar": calendar,
                "checkin_last_result": self.last_checkin_result,
                "checkin_last_time": self.last_checkin_time,
                "checkin_last_error": self.last_checkin_error,
                "last_checkin_points": points_summary["last_checkin_points"],
                "user_points": user_points,
                "points_today_date": points_summary["today_date"],
                "today_task_items": points_summary["today_task_items"],
                "today_task_count": points_summary["today_task_count"],
                "today_task_points": points_summary["today_task_points"],
                "today_checkin_points": points_summary["today_checkin_points"],
                "today_points_total": points_summary["today_points_total"],
                "points_details_error": points_error,
                "tasks": tasks,
                "tasks_total": len(tasks),
                "tasks_claimable": len(claimable_tasks),
                "tasks_claimable_list": claimable_tasks,
                "task_last_results": self.last_claim_results,
                "task_last_time": self.last_claim_time,
                "task_last_error": self.last_claim_error,
                "points_expiring_items": due_items,
                "points_expiring_total": points_expiring_total,
                "points_expiring_days": POINTS_EXPIRING_DAYS,
                "points_nearest_expire_time": nearest_due_dt,
                "points_nearest_expire_points": nearest_due.get("points") if nearest_due else None,
            }
        )

        # fire events for newly seen records
        if self._first_refresh_done:
            for record in records:
                rid = str(record.get("id") or "")
                if rid and rid not in self._seen_ids:
                    _LOGGER.info("New Oclean brush record: %s", record.get("date"))
                    payload: dict[str, Any] = {
                        "entry_id": self.entry.entry_id,
                        "device_name": record.get("deviceName"),
                        "device_mac": record.get("deviceMac"),
                        "date": record.get("date"),
                        "score": record.get("score"),
                        "clean": record.get("clean"),
                        "duration_min": round(float(record.get("timeLong") or 0) / 60, 1),
                        "amorpm": record.get("amorpm"),
                        "time12": record.get("time12"),
                    }
                    payload.update(parse_time12(record.get("time12")))
                    self.hass.bus.async_fire(EVENT_BRUSH_RECORD, payload)
        for record in records:
            rid = str(record.get("id") or "")
            if rid:
                self._seen_ids.add(rid)
        self._first_refresh_done = True
        # 下一次轮询在 1~2 小时内随机
        self.update_interval = self._next_poll_interval()
        _LOGGER.debug(
            "Oclean 下次轮询间隔: %.0f 秒", self.update_interval.total_seconds()
        )
        return data
