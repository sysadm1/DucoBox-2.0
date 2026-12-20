"""Coordinators for the DucoBox integration."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from aiohttp import ClientError
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import DucoConnectivityBoardApi, DucoConnectivityBoardApiError
from .co2_control import (
    LIMIT_KINDS,
    RESERVED_WRITES,
    LimitController,
    LimitKind,
    controlled_by,
)
from .models import DucoBoardStatus, DucoBoxInfo, DucoBoxNode, DucoNumericSetting

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=30)
OPTIONS_UPDATE_INTERVAL = timedelta(hours=1)


@dataclass
class DucoBoxRuntimeData:
    """DucoBox runtime data."""

    coordinator: DucoBoxCoordinator
    options_coordinator: DucoBoxOptionsCoordinator


type DucoBoxConfigEntry = ConfigEntry[DucoBoxRuntimeData]


@dataclass(frozen=True)
class GuardedLimit:
    """A limit guarded on one node."""

    node_id: int
    kind: LimitKind
    controller: LimitController


class DucoBoxCoordinator(DataUpdateCoordinator[dict[int, DucoBoxNode]]):
    """Class to manage fetching DucoBox data."""

    config_entry: ConfigEntry
    box_info: DucoBoxInfo

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        api: DucoConnectivityBoardApi,
        options_coordinator: DucoBoxOptionsCoordinator,
    ) -> None:
        """Initialize coordinator."""
        super().__init__(
            hass,
            logger=_LOGGER,
            name="Duco coordinator",
            update_interval=UPDATE_INTERVAL,
            config_entry=config_entry,
            always_update=False,
        )
        self.api = api
        self.config_entry = config_entry
        self._options_coordinator = options_coordinator
        self._write_lock = asyncio.Lock()
        self._last_write_at = 0.0
        self.limits: list[GuardedLimit] = []

    async def _async_wait_for_write_slot(self) -> None:
        """Respect DUCO's minimum interval between writes."""
        now = asyncio.get_running_loop().time()
        wait_time = 2.0 - (now - self._last_write_at)
        if wait_time > 0:
            await asyncio.sleep(wait_time)
        self._last_write_at = asyncio.get_running_loop().time()

    async def async_setup(self) -> None:
        """Set up the coordinator."""
        try:
            self.box_info = await self.api.async_get_box_info()
        except (ClientError, DucoConnectivityBoardApiError) as err:
            msg = f"Failed to setup coordinator: {err}"
            raise UpdateFailed(msg) from err

    @callback
    def async_setup_co2_control(self) -> None:
        """Guard a CO2 or humidity limit on every valve with such a sensor."""
        self.limits = [
            GuardedLimit(
                node.node_id,
                kind,
                LimitController(limit=kind.default, hysteresis=kind.hysteresis),
            )
            for node in self.data.values()
            if "MAN3" in (self._options_coordinator.data.get(node.node_id) or [])
            for kind in LIMIT_KINDS
            if kind.reading(node) is not None
        ]
        # Data updates only reach listeners when something changed, but the
        # controllers also depend on time, so they get their own timer.
        self.config_entry.async_on_unload(
            async_track_time_interval(
                self.hass, self._async_run_co2_control, UPDATE_INTERVAL
            )
        )

    def guarded_node_id(self, node: DucoBoxNode) -> int | None:
        """Return the guarded valve a node follows: itself or its parent."""
        guarded = {g.node_id for g in self.limits}
        if node.node_id in guarded:
            return node.node_id
        if node.parent_node_id in guarded:
            return node.parent_node_id
        return None

    def controlled_by(self, node_id: int) -> str | None:
        """Tell who chose the current state of a guarded valve or its control."""
        node = self.data.get(node_id)
        if node is None:
            return None
        valve_id = self.guarded_node_id(node)
        requests = [
            (g.kind, g.controller.requested)
            for g in self.limits
            if g.node_id == valve_id
        ]
        return controlled_by(node.state, requests)

    async def _async_run_co2_control(self, _now: datetime) -> None:
        """Request a higher level for valves whose reading stays above a limit."""
        if not self.last_update_success:
            return
        status = self._options_coordinator.board_status
        writes = None if status is None else status.api_writes_remaining
        if writes is not None and writes <= RESERVED_WRITES:
            return
        for guarded in self.limits:
            node = self.data.get(guarded.node_id)
            if node is None:
                continue
            value = guarded.kind.reading(node)
            level = guarded.controller.decide(
                node.state, node.time_state_remain, value, self.hass.loop.time()
            )
            if level is None:
                continue
            _LOGGER.debug(
                "%s on node %s is %s: %s",
                guarded.kind.key,
                guarded.node_id,
                value,
                level,
            )
            try:
                await self.async_set_ventilation_state(guarded.node_id, level)
            except HomeAssistantError as err:
                # The controller retries once the request has had time to settle.
                _LOGGER.warning(
                    "%s limit could not set node %s: %s",
                    guarded.kind.key,
                    guarded.node_id,
                    err,
                )

    async def _async_update_data(self) -> dict[int, DucoBoxNode]:
        """Update the data."""
        try:
            nodes = await self.api.async_get_nodes()
        except (ClientError, DucoConnectivityBoardApiError) as err:
            msg = f"Failed to update coordinator data: {err}"
            raise UpdateFailed(msg) from err

        return {node.node_id: node for node in nodes}

    async def async_set_ventilation_state(self, node_id: int, state: str) -> None:
        """Set the ventilation state."""
        try:
            async with self._write_lock:
                await self._async_wait_for_write_slot()
                success = await self.api.async_set_ventilation_state(node_id, state)
            if not success:
                msg = f"Failed to set ventilation state on node {node_id} to {state}"
                raise HomeAssistantError(msg)

            await self.async_request_refresh()
        except ClientError as err:
            msg = f"Failed to set ventilation state on node {node_id} to {state}: {err}"
            raise HomeAssistantError(msg) from err

    async def async_set_identify(self, node_id: int) -> None:
        """Set identify."""
        try:
            async with self._write_lock:
                await self._async_wait_for_write_slot()
                success = await self.api.async_set_identify(node_id)
            if not success:
                msg = f"Failed to set identify on node {node_id}"
                raise HomeAssistantError(msg)
        except ClientError as err:
            msg = f"Failed to set identify on node {node_id}: {err}"
            raise HomeAssistantError(msg) from err

    async def async_execute_action(
        self, action: str, *, node_id: int | None = None, value: object = None
    ) -> None:
        """Run an API-advertised box or node action."""
        try:
            async with self._write_lock:
                await self._async_wait_for_write_slot()
                await self.api.async_execute_action(
                    action, node_id=node_id, value=value
                )
            await self.async_request_refresh()
        except ClientError as err:
            target = "box" if node_id is None else f"node {node_id}"
            raise HomeAssistantError(
                f"Failed to run action {action} on {target}: {err}"
            ) from err

    async def async_patch_config(
        self, path: list[str], value: object, *, node_id: int | None = None
    ) -> None:
        """Patch one API-advertised configuration field."""
        try:
            async with self._write_lock:
                await self._async_wait_for_write_slot()
                await self.api.async_patch_config(path, value, node_id=node_id)
            await self.async_request_refresh()
        except ClientError as err:
            target = "box" if node_id is None else f"node {node_id}"
            raise HomeAssistantError(
                f"Failed to configure {'.'.join(path)} on {target}: {err}"
            ) from err


class DucoBoxOptionsCoordinator(DataUpdateCoordinator[dict[int, list[str]]]):
    """Class to manage fetching DucoBox data that rarely changes.

    Ventilation state options, board diagnostics and ranged numeric
    settings are all slow-moving (the official Modbus register map
    recommends surveying most of them once a day or one-time), so they
    are polled hourly here instead of on the node coordinator's 30s
    interval, to avoid amplifying every poll into a GET per node.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        api: DucoConnectivityBoardApi,
    ) -> None:
        """Initialize coordinator."""
        super().__init__(
            hass,
            logger=_LOGGER,
            name="Duco options coordinator",
            update_interval=OPTIONS_UPDATE_INTERVAL,
            config_entry=config_entry,
            always_update=False,
        )
        self.api = api
        self.board_status: DucoBoardStatus | None = None
        self.box_settings: dict[str, DucoNumericSetting] = {}
        self.node_settings: dict[int, dict[str, DucoNumericSetting]] = {}

    async def _async_update_data(self) -> dict[int, list[str]]:
        """Update the data."""
        try:
            options = await self.api.async_get_ventilation_state_options()
            nodes = await self.api.async_get_nodes()
            board_status = await self.api.async_get_board_status()
            box_settings = await self.api.async_get_numeric_settings()
            node_settings: dict[int, dict[str, DucoNumericSetting]] = {}
            for node in nodes:
                node_settings[node.node_id] = await self.api.async_get_numeric_settings(
                    node.node_id
                )
        except (ClientError, DucoConnectivityBoardApiError) as err:
            msg = f"Failed to get ventilation state options: {err}"
            raise UpdateFailed(msg) from err

        self.board_status = board_status
        self.box_settings = box_settings
        self.node_settings = node_settings
        return options
