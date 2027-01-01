"""Data update coordinator for the Oclean Cloud integration."""

from __future__ import annotations

import logging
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
    CONF_DEVICE_MAC,
    CONF_GROUP_ID,
    CONF_REFRESH_TOKEN,
    DEFAULT_AUTO_CHECK_IN,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EVENT_BRUSH_RECORD,
    EVENT_CHECK_IN,
)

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
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(
                seconds=int(entry.options.get("scan_interval", DEFAULT_SCAN_INTERVAL))
            ),
        )

    async def _persist_tokens(self) -> None:
        new_data = dict(self.entry.data)
        if new_data.get(CONF_ACCESS_TOKEN) != self.api.access_token:
            new_data[CONF_ACCESS_TOKEN] = self.api.access_token
            new_data[CONF_REFRESH_TOKEN] = self.api.refresh_token
            self.hass.config_entries.async_update_entry(self.entry, data=new_data)

    @property
    def auto_check_in(self) -> bool:
        return bool(self.entry.options.get(CONF_AUTO_CHECK_IN, DEFAULT_AUTO_CHECK_IN))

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
        try:
            check_info = await self.api.async_get_check_info() or {}
        except OcleanAuthError as err:
            raise UpdateFailed(f"Oclean 授权失效: {err}") from err
        except OcleanApiError as err:
            _LOGGER.debug("Oclean GetCheckInfo 失败: %s", err)
        try:
            points = await self.api.async_get_point_details() or {}
            user_points = points.get("userPoints")
        except OcleanApiError as err:
            _LOGGER.debug("Oclean GetPointDetails 失败: %s", err)

        # 自动签到：当天还没签就调用签到接口
        if (
            check_info
            and not check_info.get("isTodayCheckIn")
            and self.auto_check_in
            and self._should_attempt_checkin()
        ):
            check_info = await self._async_do_checkin(check_info)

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
                "user_points": user_points,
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
        return data
