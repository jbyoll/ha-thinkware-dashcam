"""'New clip' event entity: one event per downloaded file.

Gives a history of downloads in the logbook and a clean automation trigger
(event type = clip category, e.g. "event" or "parking").
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ThinkwareConfigEntry
from .const import CATEGORIES, SIGNAL_NEW_CLIP
from .entity import ThinkwareEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThinkwareConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([ThinkwareNewClipEvent(entry.runtime_data, "new_clip")])


class ThinkwareNewClipEvent(ThinkwareEntity, EventEntity):
    """Fires with the clip's details each time a file lands on the NAS."""

    _attr_event_types = list(CATEGORIES)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_NEW_CLIP.format(self.coordinator.entry.entry_id),
                self._on_new_clip,
            )
        )

    @callback
    def _on_new_clip(self, details: dict[str, Any]) -> None:
        # Category is the event type; the rest (name, channel, path...) are attributes.
        attrs = {k: v for k, v in details.items() if k != "category"}
        self._trigger_event(details["category"], attrs)
        self.async_write_ha_state()
