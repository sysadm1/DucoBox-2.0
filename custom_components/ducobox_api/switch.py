"""Switch entities for the DucoBox integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_ON, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import DucoBoxConfigEntry
from .coordinator import DucoBoxCoordinator, GuardedLimit
from .entity import DucoBoxEntity
from .models import DucoBoxNode


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001
    entry: DucoBoxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a control switch for each guarded limit."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        DucoBoxControlSwitch(coordinator, coordinator.data[g.node_id], g)
        for g in coordinator.limits
    )


class DucoBoxControlSwitch(DucoBoxEntity, SwitchEntity, RestoreEntity):
    """Turn the CO2 or humidity limit of one valve on or off."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: DucoBoxCoordinator,
        node: DucoBoxNode,
        guarded: GuardedLimit,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, node)
        self._controller = guarded.controller
        key = guarded.kind.key
        self._attr_translation_key = f"{key}_control"
        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}_{node.node_id}_{key}_control"
        )

    async def async_added_to_hass(self) -> None:
        """Restore the last position."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None:
            self._controller.set_enabled(enabled=last_state.state == STATE_ON)

    @property
    def is_on(self) -> bool:
        """Return whether the limit is guarded."""
        return self._controller.enabled

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Show whether the valve is currently boosted for this limit."""
        return {"boosting": self._controller.active}

    async def async_turn_on(self, **kwargs: Any) -> None:  # noqa: ARG002
        """Start guarding the limit."""
        self._controller.set_enabled(enabled=True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:  # noqa: ARG002
        """Stop guarding the limit; a running level ends by itself."""
        self._controller.set_enabled(enabled=False)
        self.async_write_ha_state()
