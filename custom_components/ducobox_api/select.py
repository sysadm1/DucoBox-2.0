"""Select entities for the DucoBox integration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import DucoBoxConfigEntry
from .co2_control import LIMIT_LEVELS
from .coordinator import DucoBoxCoordinator, DucoBoxOptionsCoordinator, GuardedLimit
from .entity import DucoBoxEntity
from .models import DucoBoxNode


@dataclass(frozen=True, kw_only=True)
class DucoBoxSelectEntityDescription(SelectEntityDescription):
    """Describes a DucoBox select entity."""

    value_fn: Callable[[DucoBoxNode], str | None]
    options_fn: Callable[[DucoBoxOptionsCoordinator, int], list[str]]
    select_fn: Callable[[DucoBoxCoordinator, int, str], Awaitable[None]]


VENTILATION_STATE = DucoBoxSelectEntityDescription(
    key="ventilation_state",
    translation_key="ventilation_state",
    value_fn=lambda data: data.state,
    options_fn=lambda coordinator, node_id: coordinator.data.get(node_id, []),
    select_fn=lambda coordinator, node_id, option: (
        coordinator.async_set_ventilation_state(node_id, option)
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001
    entry: DucoBoxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Duco selects."""
    coordinator = entry.runtime_data.coordinator
    options_coordinator = entry.runtime_data.options_coordinator

    entities = [
        DucoBoxSelectEntity(coordinator, options_coordinator, node, VENTILATION_STATE)
        for node in coordinator.data.values()
        if options_coordinator.data.get(node.node_id)
    ]
    async_add_entities(entities)
    async_add_entities(
        DucoBoxLevelSelect(coordinator, coordinator.data[g.node_id], g)
        for g in coordinator.limits
    )


class DucoBoxSelectEntity(DucoBoxEntity, SelectEntity):
    """DucoBox select entity."""

    entity_description: DucoBoxSelectEntityDescription

    def __init__(
        self,
        coordinator: DucoBoxCoordinator,
        options_coordinator: DucoBoxOptionsCoordinator,
        node: DucoBoxNode,
        select_description: DucoBoxSelectEntityDescription,
    ) -> None:
        """Initialize DucoBox select entity."""
        super().__init__(coordinator, node)

        self._node_id = node.node_id
        self._options_coordinator = options_coordinator
        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}_{node.node_id}_"
            f"{select_description.key}"
        )
        self.entity_description = select_description

    @property
    def options(self) -> list[str]:
        """Return a set of selectable options."""
        return self.entity_description.options_fn(
            self._options_coordinator, self._node_id
        )

    @property
    def current_option(self) -> str | None:
        """Return the selected option."""
        node = self.coordinator.data[self._node_id]
        return self.entity_description.value_fn(node)

    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        await self.entity_description.select_fn(self.coordinator, self._node_id, option)


class DucoBoxLevelSelect(DucoBoxEntity, SelectEntity, RestoreEntity):
    """Level a valve gets when its reading stays above the limit."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = LIMIT_LEVELS

    def __init__(
        self,
        coordinator: DucoBoxCoordinator,
        node: DucoBoxNode,
        guarded: GuardedLimit,
    ) -> None:
        """Initialize the level."""
        super().__init__(coordinator, node)
        self._controller = guarded.controller
        key = guarded.kind.key
        self._attr_translation_key = f"{key}_level"
        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}_{node.node_id}_{key}_level"
        )

    async def async_added_to_hass(self) -> None:
        """Restore the last level."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in LIMIT_LEVELS:
            self._controller.level = last_state.state

    @property
    def current_option(self) -> str:
        """Return the level."""
        return self._controller.level

    async def async_select_option(self, option: str) -> None:
        """Change the level; a running level keeps going until it ends."""
        self._controller.level = option
        self.async_write_ha_state()
