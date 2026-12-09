"""AetherTV Home Assistant integration (v1 Beta — Android TV Shield & Fire Stick)."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_PACKAGE_NAME,
    CONF_PORT,
    CONF_REMOTE_ENTITY,
    CONF_TOKEN,
    DEFAULT_PACKAGE_NAME,
    DEFAULT_PORT,
    DEFAULT_REMOTE_ENTITY,
    DOMAIN,
    HEADER_TOKEN,
    PING_TIMEOUT_SEC,
    REQUEST_TIMEOUT_SEC,
    STOP_RELEASE_DELAY_SEC,
    WAKE_POLL_INTERVAL_SEC,
    WAKE_POLL_MAX_SEC,
)

_LOGGER = logging.getLogger(__name__)


class AetherTVDevice:
    """HTTP client wrapper for one AetherTV Android TV device."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        data = entry.data
        self.device_id: str = str(data[CONF_DEVICE_ID]).lower()
        self.host: str = str(data[CONF_HOST])
        self.port: int = int(data.get(CONF_PORT, DEFAULT_PORT))
        self.token: str = str(data[CONF_TOKEN])
        self.remote_entity: str = str(data.get(CONF_REMOTE_ENTITY, DEFAULT_REMOTE_ENTITY))
        self.package_name: str = str(data.get(CONF_PACKAGE_NAME, DEFAULT_PACKAGE_NAME))

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def headers(self) -> dict[str, str]:
        return {HEADER_TOKEN: self.token, "Content-Type": "application/json"}

    def _trigger_reauth_if_401(self, status: int) -> None:
        if status == 401:
            self.entry.async_start_reauth(self.hass)

    async def get_status(self, timeout: float = PING_TIMEOUT_SEC) -> dict[str, Any] | None:
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                f"{self.base_url}/api/ha/status",
                headers=self.headers,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                self._trigger_reauth_if_401(resp.status)
                if resp.status == 200:
                    return await resp.json()
                if resp.status == 401:
                    return {"status": "unauthorized"}
        except Exception:
            return None
        return None

    async def post_json(
        self, path: str, payload: dict[str, Any], timeout: float = REQUEST_TIMEOUT_SEC
    ) -> dict[str, Any]:
        session = async_get_clientsession(self.hass)
        async with session.post(
            f"{self.base_url}{path}",
            headers=self.headers,
            json=payload,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            self._trigger_reauth_if_401(resp.status)
            data = await resp.json(content_type=None)
            if isinstance(data, dict):
                return data
            return {"status": "error", "http_status": resp.status}

    async def get_json(
        self, path: str, params: dict[str, Any] | None = None, timeout: float = REQUEST_TIMEOUT_SEC
    ) -> dict[str, Any]:
        session = async_get_clientsession(self.hass)
        clean_params: dict[str, str] = {}
        for k, v in (params or {}).items():
            if v is None or v == "":
                continue
            if isinstance(v, bool):
                clean_params[k] = "true" if v else "false"
            else:
                clean_params[k] = str(v)
        async with session.get(
            f"{self.base_url}{path}",
            headers=self.headers,
            params=clean_params,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            self._trigger_reauth_if_401(resp.status)
            data = await resp.json(content_type=None)
            if isinstance(data, dict):
                return data
            return {"status": "error", "http_status": resp.status}


def _get_devices(hass: HomeAssistant) -> dict[str, AetherTVDevice]:
    return hass.data.setdefault(DOMAIN, {}).setdefault("devices", {})


async def _resolve_device(
    hass: HomeAssistant, requested_id: str | None
) -> AetherTVDevice | None:
    """Resolve explicit device, or implicit active playing/paused device, or first device."""
    devices = _get_devices(hass)
    if not devices:
        return None
    if requested_id:
        key = requested_id.strip().lower()
        if key in devices:
            return devices[key]
        for did, dev in devices.items():
            if key in did:
                return dev

    statuses = await asyncio.gather(
        *(dev.get_status(PING_TIMEOUT_SEC) for dev in devices.values()),
        return_exceptions=True,
    )
    for dev, st in zip(devices.values(), statuses):
        if isinstance(st, dict) and st.get("state") in ("playing", "paused"):
            return dev

    return next(iter(devices.values()))


async def _enforce_max_connections_one(
    hass: HomeAssistant, target_device_id: str
) -> list[str]:
    """Stop AetherTV playback ONLY on other boxes currently playing/paused (never touches YouTube/Netflix)."""
    devices = _get_devices(hass)
    others = [d for did, d in devices.items() if did != target_device_id]
    if not others:
        return []

    statuses = await asyncio.gather(
        *(d.get_status(PING_TIMEOUT_SEC) for d in others),
        return_exceptions=True,
    )
    stopped: list[str] = []
    for dev, st in zip(others, statuses):
        if isinstance(st, dict) and st.get("state") in ("playing", "paused"):
            try:
                await dev.post_json("/api/ha/control", {"action": "stop"}, timeout=3.0)
                stopped.append(dev.device_id)
            except Exception as err:
                _LOGGER.warning("Failed to stop %s before switching: %s", dev.device_id, err)

    if stopped:
        await asyncio.sleep(STOP_RELEASE_DELAY_SEC)
    return stopped


async def _wake_and_play_background(
    hass: HomeAssistant, dev: AetherTVDevice, payload: dict[str, Any]
) -> None:
    """Wake Android TV via remote.turn_on(package_name), wait for catalog_ready=true, then send play."""
    try:
        if dev.remote_entity:
            await hass.services.async_call(
                "remote",
                "turn_on",
                {"entity_id": dev.remote_entity, "activity": dev.package_name},
                blocking=False,
            )
        deferred_payload = dict(payload)
        deferred_payload["open_search_on_ambiguous"] = True
        elapsed = 0.0
        while elapsed < WAKE_POLL_MAX_SEC:
            await asyncio.sleep(WAKE_POLL_INTERVAL_SEC)
            elapsed += WAKE_POLL_INTERVAL_SEC
            st = await dev.get_status(PING_TIMEOUT_SEC)
            if isinstance(st, dict) and st.get("status") != "unauthorized":
                if st.get("catalog_ready", True):
                    res = await dev.post_json("/api/ha/play", deferred_payload)
                    _LOGGER.info("Deferred wake+play on %s result: %s", dev.device_id, res)
                    return
        _LOGGER.warning("Timed out waiting for AetherTV catalog_ready on %s", dev.device_id)
    except Exception as err:
        _LOGGER.error("Error in deferred wake+play on %s: %s", dev.device_id, err)


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Register domain-level AetherTV services once."""
    hass.data.setdefault(DOMAIN, {})
    if hass.data[DOMAIN].get("services_registered"):
        return True

    async def handle_status(call: ServiceCall) -> ServiceResponse:
        dev = await _resolve_device(hass, call.data.get("device"))
        if not dev:
            return {"status": "error", "message": "Aucun appareil AetherTV configuré."}
        st = await dev.get_status(timeout=2.0)
        if st is None:
            return {"status": "offline", "device": dev.device_id}
        st.setdefault("device", dev.device_id)
        return st

    async def handle_search(call: ServiceCall) -> ServiceResponse:
        dev = await _resolve_device(hass, call.data.get("device"))
        if not dev:
            return {"status": "error", "message": "Aucun appareil AetherTV configuré."}
        try:
            return await dev.get_json(
                "/api/ha/search",
                {
                    "q": call.data.get("query", ""),
                    "type": call.data.get("type"),
                    "category": call.data.get("category"),
                    "unwatched": call.data.get("unwatched"),
                    "limit": call.data.get("limit", 10),
                },
            )
        except Exception as err:
            return {"status": "offline", "device": dev.device_id, "error": str(err)}

    async def handle_play(call: ServiceCall) -> ServiceResponse:
        dev = await _resolve_device(hass, call.data.get("device"))
        if not dev:
            return {"status": "error", "message": "Aucun appareil AetherTV configuré."}

        payload: dict[str, Any] = {
            "action": "play",
            "source": call.data.get("source") or "Nova",
        }
        for src, dst in (
            ("type", "type"),
            ("query", "query"),
            ("item_id", "id"),
            ("season", "season"),
            ("episode", "episode"),
        ):
            if call.data.get(src) is not None:
                payload[dst] = call.data[src]

        stopped = await _enforce_max_connections_one(hass, dev.device_id)

        st = await dev.get_status(PING_TIMEOUT_SEC)
        if st is None:
            hass.async_create_task(_wake_and_play_background(hass, dev, payload))
            return {
                "status": "waking_up",
                "device": dev.device_id,
                "stopped_devices": stopped,
                "message": f"Réveil de {dev.device_id} et lancement en cours.",
            }
        if st.get("status") == "unauthorized":
            return st

        try:
            res = await dev.post_json("/api/ha/play", payload)
            res.setdefault("device", dev.device_id)
            if stopped:
                res["stopped_devices"] = stopped
            return res
        except Exception as err:
            return {"status": "error", "device": dev.device_id, "error": str(err)}

    async def handle_control(call: ServiceCall) -> ServiceResponse:
        dev = await _resolve_device(hass, call.data.get("device"))
        if not dev:
            return {"status": "error", "message": "Aucun appareil AetherTV configuré."}
        payload: dict[str, Any] = {
            "action": call.data["action"],
            "source": call.data.get("source") or "Nova",
        }
        if call.data.get("delta_sec") is not None:
            payload["delta_sec"] = int(call.data["delta_sec"])
        try:
            res = await dev.post_json("/api/ha/control", payload)
            res.setdefault("device", dev.device_id)
            return res
        except Exception as err:
            return {"status": "offline", "device": dev.device_id, "error": str(err)}

    async def handle_resume(call: ServiceCall) -> ServiceResponse:
        dev = await _resolve_device(hass, call.data.get("device"))
        if not dev:
            return {"status": "error", "message": "Aucun appareil AetherTV configuré."}
        try:
            return await dev.get_json("/api/ha/resume")
        except Exception as err:
            return {"status": "offline", "device": dev.device_id, "error": str(err)}

    for svc_name, handler in (
        ("status", handle_status),
        ("search", handle_search),
        ("play", handle_play),
        ("control", handle_control),
        ("resume", handle_resume),
    ):
        hass.services.async_register(
            DOMAIN, svc_name, handler, supports_response=SupportsResponse.OPTIONAL
        )
    hass.data[DOMAIN]["services_registered"] = True
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up an AetherTV device from a config entry."""
    await async_setup(hass, {})
    dev = AetherTVDevice(hass, entry)
    _get_devices(hass)[dev.device_id] = dev
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload an AetherTV config entry."""
    device_id = str(entry.data.get(CONF_DEVICE_ID, "")).lower()
    _get_devices(hass).pop(device_id, None)
    return True
