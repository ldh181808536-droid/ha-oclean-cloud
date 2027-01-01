"""Thin async client for the Oclean cloud API (careapi.oclean.com)."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlencode

import aiohttp

from .const import (
    API_BE_DUE_POINTS,
    API_BRUSH_DATA,
    API_BRUSH_HEAD,
    API_CHECK_INFO,
    API_CHECK_IN,
    API_FAMILY_SPACE,
    API_LOGIN,
    API_POINT_DETAILS,
    API_REFRESH,
    API_TASK_CLAIM,
    API_TASK_LIST,
    API_WASH_HEAD_INFO,
    APP_VERSION,
    BASE_URL,
)

_LOGGER = logging.getLogger(__name__)

CODE_TOKEN_INVALID = 4003


class OcleanApiError(Exception):
    """Generic API error."""


class OcleanAuthError(OcleanApiError):
    """Authentication failed."""


class OcleanApi:
    """Minimal client for the Oclean mobile app cloud endpoints."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        phone: str,
        password: str,
        access_token: str | None = None,
        refresh_token: str | None = None,
    ) -> None:
        self._session = session
        self.phone = phone
        self.password = password
        self.access_token = access_token
        self.refresh_token = refresh_token
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ helpers
    def _headers(self, auth: bool = True) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "AppLanguage": "zh",
            "AppVersion": APP_VERSION,
            "AppAgent": "zn",
            "User-Agent": f"OcleanCare/{APP_VERSION}",
        }
        if auth:
            headers["Authorization"] = f"Bearer {self.access_token}"
        return headers

    async def _raw_post(self, path: str, payload: dict[str, Any], auth: bool = True) -> dict[str, Any]:
        url = BASE_URL + path
        try:
            async with self._session.post(
                url,
                data=json.dumps(payload),
                headers=self._headers(auth),
                timeout=aiohttp.ClientTimeout(total=25),
            ) as resp:
                body = await resp.text()
                status = resp.status
        except asyncio.TimeoutError as err:
            raise OcleanApiError(f"Timeout calling {path}") from err
        except aiohttp.ClientError as err:
            raise OcleanApiError(f"Network error calling {path}: {err}") from err

        if status >= 500:
            raise OcleanApiError(f"Server error {status} on {path}")
        try:
            data = json.loads(body)
        except ValueError as err:
            raise OcleanApiError(f"Invalid JSON from {path} ({status}): {body[:200]}") from err
        if status >= 400 and not isinstance(data, dict):
            raise OcleanApiError(f"HTTP {status} on {path}")
        if status >= 400 and isinstance(data, dict) and "state" not in data:
            raise OcleanApiError(f"HTTP {status} on {path}: {body[:200]}")
        return data

    async def _post(self, path: str, payload: dict[str, Any] | None = None, auth: bool = True) -> dict[str, Any]:
        payload = payload or {}
        data = await self._raw_post(path, payload, auth=auth)
        if data.get("state") is False and data.get("code") == CODE_TOKEN_INVALID and auth:
            _LOGGER.debug("Oclean token invalid, refreshing")
            await self.async_refresh_token()
            data = await self._raw_post(path, payload, auth=auth)
        if data.get("state") is False:
            raise OcleanApiError(
                f"{path} failed: {data.get('code')} {data.get('msg')}"
            )
        return data.get("data") or {}

    # ------------------------------------------------------------------- auth
    async def async_login(self) -> None:
        """Sign in with phone + password and keep the resulting tokens."""
        async with self._lock:
            data = await self._raw_post(
                API_LOGIN,
                {"client": 3, "cellPhone": self.phone, "password": self.password},
                auth=False,
            )
            if data.get("state") is False:
                raise OcleanAuthError(
                    f"登录失败: {data.get('code')} {data.get('msg')}"
                )
            jwt = (data.get("data") or {}).get("jwt") or {}
            self.access_token = jwt.get("accessToken")
            self.refresh_token = jwt.get("refreshToken")
            if not self.access_token:
                raise OcleanAuthError("登录失败: 未返回 accessToken")

    async def _raw_get(self, path: str, bearer: str | None = None) -> dict[str, Any]:
        url = BASE_URL + path
        headers = self._headers(auth=False)
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        try:
            async with self._session.get(
                url, headers=headers, timeout=aiohttp.ClientTimeout(total=25)
            ) as resp:
                body = await resp.text()
                status = resp.status
        except asyncio.TimeoutError as err:
            raise OcleanApiError(f"Timeout calling {path}") from err
        except aiohttp.ClientError as err:
            raise OcleanApiError(f"Network error calling {path}: {err}") from err
        if status >= 400:
            raise OcleanApiError(f"HTTP {status} on {path}: {body[:200]}")
        try:
            return json.loads(body)
        except ValueError as err:
            raise OcleanApiError(f"Invalid JSON from {path}: {body[:200]}") from err

    async def async_refresh_token(self) -> None:
        """Refresh the access token, falling back to a fresh login.

        The Oclean cloud exposes RefreshAccessToken as a GET endpoint that
        expects the refresh token in the Authorization header.
        """
        async with self._lock:
            if self.refresh_token:
                try:
                    data = await self._raw_get(API_REFRESH, bearer=self.refresh_token)
                except OcleanApiError as err:
                    _LOGGER.debug("Oclean refresh call failed: %s", err)
                    data = {}
                if data.get("state"):
                    payload = data.get("data") or {}
                    access = payload.get("accessToken") or payload.get("jwt", {}).get("accessToken")
                    if access:
                        self.access_token = access
                        self.refresh_token = payload.get("refreshToken") or self.refresh_token
                        return
            # fallback: full login with stored credentials
            self.refresh_token = None
            data = await self._raw_post(
                API_LOGIN,
                {"client": 3, "cellPhone": self.phone, "password": self.password},
                auth=False,
            )
            if data.get("state") is False:
                raise OcleanAuthError(
                    f"刷新登录失败: {data.get('code')} {data.get('msg')}"
                )
            jwt = (data.get("data") or {}).get("jwt") or {}
            self.access_token = jwt.get("accessToken")
            self.refresh_token = jwt.get("refreshToken")
            if not self.access_token:
                raise OcleanAuthError("刷新登录失败: 未返回 accessToken")

    # ------------------------------------------------------------------- data
    async def async_get_family_space(self) -> dict[str, Any]:
        return await self._post(API_FAMILY_SPACE)

    async def async_get_brush_data(
        self, group_id: str, begin: date, end: date
    ) -> list[dict[str, Any]]:
        """Return brush records between begin and end (inclusive, yyyy-MM-dd)."""
        data = await self._post(
            API_BRUSH_DATA,
            {
                "GroupId": str(group_id),
                "BeginTime": begin.isoformat(),
                "EndTime": end.isoformat(),
            },
        )
        records = data.get("dateArr") or []
        return [r for r in records if isinstance(r, dict)]

    async def async_get_brush_head(self, device_mac: str) -> dict[str, Any]:
        return await self._post(API_BRUSH_HEAD, {"DeviceMac": device_mac})

    async def async_get_wash_head_info(self, device_mac: str, group_id: str) -> dict[str, Any]:
        try:
            return await self._post(
                API_WASH_HEAD_INFO, {"DeviceMac": device_mac, "GroupId": str(group_id)}
            )
        except OcleanApiError:
            return {}

    # ------------------------------------------------------------------ 签到/积分
    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Authenticated GET with the same 4003 refresh-retry as _post."""
        full = path
        if params:
            full = f"{path}?{urlencode({k: v for k, v in params.items() if v is not None})}"
        data = await self._raw_get(full, bearer=self.access_token)
        if data.get("state") is False and data.get("code") == CODE_TOKEN_INVALID:
            _LOGGER.debug("Oclean token invalid on GET %s, refreshing", path)
            await self.async_refresh_token()
            data = await self._raw_get(full, bearer=self.access_token)
        if data.get("state") is False:
            raise OcleanApiError(f"{path} failed: {data.get('code')} {data.get('msg')}")
        return data.get("data") or {}

    async def async_get_check_info(self) -> dict[str, Any]:
        """每日签到日历状态（mall/v1/CheckIn/GetCheckInfo）。"""
        return await self._get(API_CHECK_INFO)

    async def async_check_in(self, which_day: int, check_type: int = 0) -> dict[str, Any]:
        """执行签到。

        checkType=0 为今日签到（App 首页自动签到时同样传 0），
        checkType=1 为补签（消耗积分）；whichDay 取 GetCheckInfo 的
        dateNowIndex（App 主页面用的是 weekday-1，两者一致：周一=0 … 周日=6）。
        """
        return await self._post(
            API_CHECK_IN, {"checkType": int(check_type), "whichDay": int(which_day)}
        )

    async def async_get_point_details(self) -> dict[str, Any]:
        """积分余额与明细（mall/v1/Point/GetPointDetails）。"""
        return await self._get(API_POINT_DETAILS, {"pageStart": 1, "pageSize": 20})

    async def async_get_be_due_points(self, days: int = 7) -> dict[str, Any]:
        """即将过期的积分（mall/v1/Point/GetBeDuePoints），App 传 days=7。"""
        return await self._get(
            API_BE_DUE_POINTS, {"pageStart": 1, "pageSize": 20, "days": int(days)}
        )

    async def async_get_task_list(self) -> list[dict[str, Any]]:
        """积分任务列表（Romap/v1/AppTask/GetTaskList）。

        state: 0=已领取 1=可领取 2=去完成 3=未完成 4=空
        """
        data = await self._get(API_TASK_LIST)
        tasks = data.get("taskList") or []
        return [t for t in tasks if isinstance(t, dict)]

    async def async_claim_task(self, task_id: str) -> dict[str, Any]:
        """领取已完成任务的积分奖励。

        App 里点击“领取”实际调用 mall/v3/AppTask/GetTaskWords，body 为 {"taskId": ...}，
        返回 {"text": "..."}，随后 App 会重新拉取任务列表与积分。
        """
        return await self._post(API_TASK_CLAIM, {"taskId": str(task_id)})


def window_for_records(days_back: int = 7) -> tuple[date, date]:
    """(begin, end) date window used when polling brush records."""
    today = date.today()
    return today - timedelta(days=max(days_back - 1, 0)), today
