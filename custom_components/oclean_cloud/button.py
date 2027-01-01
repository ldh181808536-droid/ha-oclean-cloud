"""Button platform for the Oclean Cloud integration."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import OcleanApiError
from .const import DOMAIN
from .coordinator import OcleanCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: OcleanCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [OcleanCheckInButton(coordinator, entry), OcleanClaimTasksButton(coordinator, entry)]
    )


class OcleanCheckInButton(CoordinatorEntity[OcleanCoordinator], ButtonEntity):
    """手动触发一次 Oclean 每日签到（已签则自动跳过）。"""

    _attr_name = "立即签到"
    _attr_icon = "mdi:calendar-check"

    def __init__(self, coordinator: OcleanCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_checkin_button"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Oclean",
            model="X Pro 20",
            serial_number=coordinator.device_mac,
        )

    async def async_press(self) -> None:
        try:
            await self.coordinator.async_trigger_check_in()
        except OcleanApiError as err:
            raise HomeAssistantError(f"Oclean 签到失败: {err}") from err


class OcleanClaimTasksButton(CoordinatorEntity[OcleanCoordinator], ButtonEntity):
    """手动检查并领取所有可领取的积分任务奖励。"""

    _attr_name = "立即领取任务"
    _attr_icon = "mdi:gift-open-outline"

    def __init__(self, coordinator: OcleanCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_claim_tasks_button"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Oclean",
            model="X Pro 20",
            serial_number=coordinator.device_mac,
        )

    async def async_press(self) -> None:
        try:
            await self.coordinator.async_trigger_claim_tasks()
        except OcleanApiError as err:
            raise HomeAssistantError(f"Oclean 领取任务积分失败: {err}") from err
