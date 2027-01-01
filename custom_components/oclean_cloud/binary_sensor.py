"""Binary sensors for the Oclean Cloud integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import BRUSH_HEAD_LIFE_DAYS, DOMAIN
from .coordinator import OcleanCoordinator


@dataclass(frozen=True, kw_only=True)
class OcleanBinaryDescription(BinarySensorEntityDescription):
    value_fn: Callable[[dict[str, Any]], bool | None]


BINARY_SENSORS: tuple[OcleanBinaryDescription, ...] = (
    OcleanBinaryDescription(
        key="brush_head_due",
        name="刷头该更换",
        device_class=BinarySensorDeviceClass.PROBLEM,
        icon="mdi:toothbrush-paste",
        value_fn=lambda d: int(d.get("brush_head_days_used") or 0) >= BRUSH_HEAD_LIFE_DAYS,
    ),
    OcleanBinaryDescription(
        key="brushed_today",
        name="今天已刷牙",
        icon="mdi:tooth-outline",
        value_fn=lambda d: int(d.get("today_count") or 0) > 0,
    ),
    OcleanBinaryDescription(
        key="checkin_done",
        name="今天已签到",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        icon="mdi:calendar-check-outline",
        value_fn=lambda d: bool(d.get("checkin_today")),
    ),
    OcleanBinaryDescription(
        key="tasks_claimable_available",
        name="有可领取积分任务",
        icon="mdi:gift-open-outline",
        value_fn=lambda d: int(d.get("tasks_claimable") or 0) > 0,
    ),
    OcleanBinaryDescription(
        key="points_expiring_soon",
        name="有积分即将过期",
        device_class=BinarySensorDeviceClass.PROBLEM,
        icon="mdi:clock-alert-outline",
        value_fn=lambda d: int(d.get("points_expiring_total") or 0) > 0,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: OcleanCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(OcleanBinarySensor(coordinator, entry, desc) for desc in BINARY_SENSORS)


class OcleanBinarySensor(CoordinatorEntity[OcleanCoordinator], BinarySensorEntity):
    """Binary state derived from Oclean cloud statistics."""

    _attr_has_entity_name = False
    entity_description: OcleanBinaryDescription

    def __init__(
        self,
        coordinator: OcleanCoordinator,
        entry: ConfigEntry,
        description: OcleanBinaryDescription,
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
    def is_on(self) -> bool | None:
        if not self.coordinator.data:
            return None
        return self.entity_description.value_fn(self.coordinator.data)
