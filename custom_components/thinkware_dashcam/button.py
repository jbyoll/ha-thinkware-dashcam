"""'Sync now' button: check for the cam and download immediately."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ThinkwareConfigEntry
from .entity import ThinkwareEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThinkwareConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([ThinkwareSyncButton(entry.runtime_data, "sync_now")])


class ThinkwareSyncButton(ThinkwareEntity, ButtonEntity):
    """Runs the normal poll now (probe + sync if reachable)."""

    async def async_press(self) -> None:
        await self.coordinator.async_request_refresh()
