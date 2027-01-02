"""Sensor platform for the Oclean Cloud integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import BRUSH_HEAD_LIFE_DAYS, DOMAIN
from .coordinator import OcleanCoordinator


@dataclass(frozen=True, kw_only=True)
class OcleanSensorDescription(SensorEntityDescription):
    """Describes an Oclean sensor."""

    value_fn: Callable[[dict[str, Any]], Any]


def _score_value(value: Any) -> int | float | None:
    """Return the Oclean 0-100 brush score without a percent unit."""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() else round(number, 1)


def _last_checkin_points(data: dict[str, Any]) -> Any:
    """Return the latest check-in reward from live state or cloud point details."""
    last = data.get("checkin_last_result") or {}
    if last.get("getPoints") is not None:
        return last.get("getPoints")
    return data.get("last_checkin_points")


SENSORS: tuple[OcleanSensorDescription, ...] = (
    OcleanSensorDescription(
        key="last_brush",
        translation_key="last_brush",
        name="最近刷牙时间",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d: d.get("last_brush"),
    ),
    OcleanSensorDescription(
        key="last_score",
        translation_key="last_score",
        name="最近刷牙评分",
        native_unit_of_measurement="分",
        suggested_display_precision=0,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:star-circle",
        value_fn=lambda d: _score_value(d.get("last_score")),
    ),
    OcleanSensorDescription(
        key="last_duration",
        translation_key="last_duration",
        name="最近刷牙时长",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:timer-outline",
        value_fn=lambda d: d.get("last_duration"),
    ),
    OcleanSensorDescription(
        key="last_clean",
        translation_key="last_clean",
        name="最近清洁度",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:toothbrush",
        value_fn=lambda d: d.get("last_clean"),
    ),
    OcleanSensorDescription(
        key="today_count",
        translation_key="today_count",
        name="今日刷牙次数",
        icon="mdi:counter",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.get("today_count"),
    ),
    OcleanSensorDescription(
        key="today_minutes",
        translation_key="today_minutes",
        name="今日刷牙总时长",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:timer-sand",
        value_fn=lambda d: round((d.get("today_seconds") or 0) / 60, 1),
    ),
    OcleanSensorDescription(
        key="week_avg",
        translation_key="week_avg",
        name="近7日均分",
        native_unit_of_measurement="分",
        suggested_display_precision=0,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:chart-line",
        value_fn=lambda d: _score_value(d.get("group_seven_avg") or d.get("week_avg")),
    ),
    OcleanSensorDescription(
        key="week_count",
        translation_key="week_count",
        name="近7天刷牙次数",
        icon="mdi:calendar-week",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.get("week_count"),
    ),
    OcleanSensorDescription(
        key="brush_head_days_used",
        translation_key="brush_head_days_used",
        name="刷头已用天数",
        native_unit_of_measurement=UnitOfTime.DAYS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:calendar-clock",
        value_fn=lambda d: d.get("brush_head_days_used"),
    ),
    OcleanSensorDescription(
        key="brush_head_uses",
        translation_key="brush_head_uses",
        name="刷头使用次数",
        icon="mdi:counter",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.get("brush_head_uses"),
    ),
    OcleanSensorDescription(
        key="brush_head_days_left",
        translation_key="brush_head_days_left",
        name="刷头剩余天数",
        native_unit_of_measurement=UnitOfTime.DAYS,
        icon="mdi:toothbrush-paste",
        value_fn=lambda d: max(
            BRUSH_HEAD_LIFE_DAYS - int(d.get("brush_head_days_used") or 0), 0
        ),
    ),
    OcleanSensorDescription(
        key="user_points",
        translation_key="user_points",
        name="积分余额",
        icon="mdi:star-four-points",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.get("user_points"),
    ),
    OcleanSensorDescription(
        key="checkin_streak",
        translation_key="checkin_streak",
        name="连续签到天数",
        native_unit_of_measurement=UnitOfTime.DAYS,
        icon="mdi:calendar-check",
        value_fn=lambda d: d.get("checkin_streak"),
    ),
    OcleanSensorDescription(
        key="checkin_days",
        translation_key="checkin_days",
        name="本周期已签到天数",
        icon="mdi:calendar-month",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.get("checkin_days"),
    ),
    OcleanSensorDescription(
        key="checkin_today_points",
        translation_key="checkin_today_points",
        name="今日签到可得积分",
        icon="mdi:star-plus-outline",
        value_fn=lambda d: d.get("checkin_can_get_points"),
    ),
    OcleanSensorDescription(
        key="checkin_last_points",
        translation_key="checkin_last_points",
        name="上次签到获得积分",
        icon="mdi:gift-outline",
        value_fn=_last_checkin_points,
    ),
    OcleanSensorDescription(
        key="today_task_count",
        translation_key="today_task_count",
        name="今日已领任务",
        native_unit_of_measurement="个",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:clipboard-check",
        value_fn=lambda d: int(d.get("today_task_count") or 0),
    ),
    OcleanSensorDescription(
        key="today_task_points",
        translation_key="today_task_points",
        name="今日任务积分",
        native_unit_of_measurement="分",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:star-plus-outline",
        value_fn=lambda d: int(d.get("today_task_points") or 0),
    ),
    OcleanSensorDescription(
        key="tasks_claimable",
        translation_key="tasks_claimable",
        name="可领取任务数",
        icon="mdi:clipboard-check-outline",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.get("tasks_claimable"),
    ),
    OcleanSensorDescription(
        key="points_expiring",
        translation_key="points_expiring",
        name="即将过期积分",
        icon="mdi:alert-decagram-outline",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.get("points_expiring_total"),
    ),
    OcleanSensorDescription(
        key="points_nearest_expire_time",
        translation_key="points_nearest_expire_time",
        name="最近过期时间",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:clock-alert-outline",
        value_fn=lambda d: d.get("points_nearest_expire_time"),
    ),
    OcleanSensorDescription(
        key="points_nearest_expire_points",
        translation_key="points_nearest_expire_points",
        name="最近过期积分",
        icon="mdi:star-minus-outline",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.get("points_nearest_expire_points"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: OcleanCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(OcleanSensor(coordinator, entry, desc) for desc in SENSORS)


class OcleanSensor(CoordinatorEntity[OcleanCoordinator], SensorEntity):
    """A single Oclean statistic sensor."""

    _attr_has_entity_name = False
    entity_description: OcleanSensorDescription

    def __init__(
        self,
        coordinator: OcleanCoordinator,
        entry: ConfigEntry,
        description: OcleanSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_name = description.name
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Oclean",
            model="X Pro 20",
            serial_number=coordinator.device_mac,
        )

    @property
    def native_value(self) -> Any:
        if not self.coordinator.data:
            return None
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        data = self.coordinator.data or {}
        if self.entity_description.key == "last_score":
            return {
                "am_pm": "早晨" if data.get("last_amorpm") == 1 else "晚上",
                "time12": data.get("last_time12"),
                "pressure12": data.get("last_pressure12"),
                "valid": data.get("last_valid"),
                "record_id": data.get("last_record_id"),
            }
        if self.entity_description.key == "week_avg":
            return {
                "trend": data.get("group_seven_trend"),
                "records": len(data.get("records") or []),
            }
        if self.entity_description.key == "brush_head_days_left":
            return {
                "replace_count": data.get("brush_head_replace_count"),
                "life_days": BRUSH_HEAD_LIFE_DAYS,
            }
        if self.entity_description.key == "user_points":
            last = data.get("checkin_last_result") or {}
            last_get_points = last.get("getPoints")
            if last_get_points is None:
                last_get_points = data.get("last_checkin_points")
            return {
                "last_check_in": data.get("checkin_last_time"),
                "last_get_points": last_get_points,
                "last_extra_points": last.get("extraPoints"),
                "last_continue_days": last.get("continueDays"),
                "last_copywriting": last.get("copywriting"),
                "last_error": data.get("checkin_last_error"),
                "calendar": data.get("checkin_calendar"),
                "checkin_spend_points": data.get("checkin_spend_points"),
                "cycle_days": data.get("checkin_cycle_days"),
                "max_days": data.get("checkin_max_days"),
                "expiring_points": data.get("points_expiring_total"),
            }
        if self.entity_description.key in ("today_task_count", "today_task_points"):
            return {
                "date": data.get("points_today_date"),
                "today_task_count": data.get("today_task_count", 0),
                "today_task_points": data.get("today_task_points", 0),
                "today_task_items": data.get("today_task_items") or [],
                "today_checkin_points": data.get("today_checkin_points", 0),
                "today_points_total": data.get("today_points_total", 0),
                "points_error": data.get("points_details_error"),
            }
        if self.entity_description.key == "tasks_claimable":
            return {
                "claimable_tasks": data.get("tasks_claimable_list") or [],
                "tasks": data.get("tasks") or [],
                "last_claim_time": data.get("task_last_time"),
                "last_claim_error": data.get("task_last_error"),
                "last_claim_results": data.get("task_last_results") or [],
            }
        if self.entity_description.key == "points_expiring":
            nearest = data.get("points_nearest_expire_time")
            return {
                "items": data.get("points_expiring_items") or [],
                "total": data.get("points_expiring_total"),
                "window_days": data.get("points_expiring_days"),
                "nearest_expire_time": nearest.isoformat() if hasattr(nearest, "isoformat") else nearest,
                "nearest_expire_points": data.get("points_nearest_expire_points"),
            }
        return None
