"""Where the car was in its newest clip with a GPS fix.

Not live: the camera has no mobile data, so this moves when clips sync.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import ThinkwareConfigEntry
from .entity import ThinkwareEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThinkwareConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([ThinkwareLastPosition(entry.runtime_data, "last_position")])


class ThinkwareLastPosition(ThinkwareEntity, TrackerEntity, RestoreEntity):
    """GPS position from the newest synced clip."""

    _attr_source_type = SourceType.GPS

    def __init__(self, coordinator, key: str) -> None:
        super().__init__(coordinator, key)
        self._fix: dict[str, Any] | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        library = self.coordinator.library
        # Keep the last known position across restarts until a newer clip.
        if (last := await self.async_get_last_state()) and "latitude" in last.attributes:
            self._fix = {
                "latitude": last.attributes["latitude"],
                "longitude": last.attributes["longitude"],
                "recorded": last.attributes.get("recorded"),
            }
            if not library.latest_fix:
                library.latest_fix = dict(self._fix)
        library.on_new_fix.append(self._on_fix)
        self.async_on_remove(lambda: library.on_new_fix.remove(self._on_fix))

    @callback
    def _on_fix(self) -> None:
        self._fix = self.coordinator.library.latest_fix
        self.async_write_ha_state()

    @property
    def latitude(self) -> float | None:
        return self._fix["latitude"] if self._fix else None

    @property
    def longitude(self) -> float | None:
        return self._fix["longitude"] if self._fix else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        # Clip time (camera local) the position comes from.
        return {"recorded": self._fix.get("recorded")} if self._fix else {}
