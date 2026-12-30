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
    CONF_DEVICE_MAC,
    CONF_GROUP_ID,
    CONF_REFRESH_TOKEN,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EVENT_BRUSH_RECORD,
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
