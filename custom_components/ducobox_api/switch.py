"""Switch entities for the DucoBox integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_ON, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import DucoBoxConfigEntry
from .co2_control import Co2Controller
from .coordinator import DucoBoxCoordinator
from .entity import DucoBoxEntity
from .models import DucoBoxNode


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001
    entry: DucoBoxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a CO2 control switch for each valve with a CO2 sensor."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        DucoBoxCo2ControlSwitch(coordinator, coordinator.data[node_id], controller)
        for node_id, controller in coordinator.co2_controllers.items()
    )


class DucoBoxCo2ControlSwitch(DucoBoxEntity, SwitchEntity, RestoreEntity):
    """Turn the CO2 limit of one valve on or off."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "co2_control"

    def __init__(
        self,
        coordinator: DucoBoxCoordinator,
        node: DucoBoxNode,
        controller: Co2Controller,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, node)
        self._controller = controller
        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}_{node.node_id}_co2_control"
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
        """Show whether the valve is currently boosted for CO2."""
        return {"boosting": self._controller.active}

    async def async_turn_on(self, **kwargs: Any) -> None:  # noqa: ARG002
        """Start guarding the limit."""
        self._controller.set_enabled(enabled=True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:  # noqa: ARG002
        """Stop guarding the limit; a running level ends by itself."""
        self._controller.set_enabled(enabled=False)
        self.async_write_ha_state()
