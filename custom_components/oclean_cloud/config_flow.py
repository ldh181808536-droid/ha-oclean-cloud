"""Config flow for the Oclean Cloud integration."""

from __future__ import annotations

import logging
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, OptionsFlow, ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import OcleanApi, OcleanApiError, OcleanAuthError
from .const import (
    CONF_AUTO_CHECK_IN,
    CONF_AUTO_CLAIM_TASKS,
    CONF_DEVICE_MAC,
    CONF_DEVICE_NAME,
    CONF_GROUP_ID,
    CONF_PASSWORD,
    CONF_PHONE,
    DEFAULT_AUTO_CHECK_IN,
    DEFAULT_AUTO_CLAIM_TASKS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PHONE): str,
        vol.Required(CONF_PASSWORD): str,
    }
)


class OcleanCloudConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the phone/password login and group selection."""

    VERSION = 1

    def __init__(self) -> None:
        self._phone: str | None = None
        self._password: str | None = None
        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._groups: dict[str, dict[str, Any]] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            api = OcleanApi(
                async_get_clientsession(self.hass),
                user_input[CONF_PHONE].strip(),
                user_input[CONF_PASSWORD],
            )
            try:
                await api.async_login()
                family = await api.async_get_family_space()
            except OcleanAuthError:
                errors["base"] = "auth_failed"
            except OcleanApiError as err:
                _LOGGER.warning("Oclean API error during setup: %s", err)
                errors["base"] = "cannot_connect"
            else:
                self._phone = user_input[CONF_PHONE].strip()
                self._password = user_input[CONF_PASSWORD]
                self._access_token = api.access_token
                self._refresh_token = api.refresh_token
                groups: dict[str, dict[str, Any]] = {}
                for member in (family or {}).get("family") or []:
                    nick = member.get("nickName") or "家庭成员"
                    for gdata in member.get("familyData") or []:
                        gid = str(gdata.get("groupId") or "")
                        if not gid:
                            continue
                        groups[gid] = {
                            "nick": nick,
                            "avg": gdata.get("sevenAverAge") or 0,
                            "trend": gdata.get("servenClean") or [],
                        }
                if not groups:
                    errors["base"] = "no_device"
                else:
                    self._groups = groups
                    return await self.async_step_device()
        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_SCHEMA, errors=errors
        )

    async def async_step_device(self, user_input: dict[str, Any] | None = None):
        """Let the user pick which group (i.e. which brush) to track."""
        errors: dict[str, str] = {}
        if user_input is not None:
            group_id = str(user_input[CONF_GROUP_ID])
            api = OcleanApi(
                async_get_clientsession(self.hass),
                self._phone or "",
                self._password or "",
                access_token=self._access_token,
                refresh_token=self._refresh_token,
            )
            device_mac = ""
            device_name = "Oclean"
            try:
                from datetime import date, timedelta

                records = await api.async_get_brush_data(
                    group_id, date.today() - timedelta(days=89), date.today()
                )
            except (OcleanApiError, OcleanAuthError) as err:
                _LOGGER.debug("No records for group %s: %s", group_id, err)
                records = []
            if records:
                latest = max(records, key=lambda r: r.get("date") or "")
                device_mac = latest.get("deviceMac") or ""
                device_name = latest.get("deviceName") or device_mac or "Oclean"
            if not device_mac:
                errors["base"] = "no_device"
            else:
                await self.async_set_unique_id(f"{group_id}_{device_mac}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=device_name,
                    data={
                        CONF_PHONE: self._phone,
                        CONF_PASSWORD: self._password,
                        CONF_GROUP_ID: group_id,
                        CONF_DEVICE_MAC: device_mac,
                        CONF_DEVICE_NAME: device_name,
                        "access_token": self._access_token,
                        "refresh_token": self._refresh_token,
                    },
                )

        options = []
        for gid, info in self._groups.items():
            label = f"{info['nick']} · 分组 {gid[-4:]} (7日均分 {info['avg']})"
            options.append((gid, label))
        schema = vol.Schema({vol.Required(CONF_GROUP_ID): vol.In(dict(options))})
        return self.async_show_form(step_id="device", data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return OcleanOptionsFlow()


class OcleanOptionsFlow(OptionsFlow):
    """Options: polling interval."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        schema = vol.Schema(
            {
                vol.Optional(
                    "scan_interval",
                    default=self.config_entry.options.get(
                        "scan_interval", DEFAULT_SCAN_INTERVAL
                    ),
                ): vol.All(vol.Coerce(int), vol.Range(min=60, max=3600)),
                vol.Optional(
                    CONF_AUTO_CHECK_IN,
                    default=self.config_entry.options.get(
                        CONF_AUTO_CHECK_IN, DEFAULT_AUTO_CHECK_IN
                    ),
                ): bool,
                vol.Optional(
                    CONF_AUTO_CLAIM_TASKS,
                    default=self.config_entry.options.get(
                        CONF_AUTO_CLAIM_TASKS, DEFAULT_AUTO_CLAIM_TASKS
                    ),
                ): bool,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
