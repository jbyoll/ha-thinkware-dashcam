"""Shared base entity: one HA device per dash cam."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import ThinkwareCoordinator


class ThinkwareEntity(CoordinatorEntity[ThinkwareCoordinator]):
    """Base class wiring entities to the coordinator and device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: ThinkwareCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.entry
        # unique_id of the entry is the camera's uuid (set by the config flow).
        self._attr_unique_id = f"{entry.unique_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id)},
            manufacturer="Thinkware",
            model=entry.data.get("model") or "Dash cam",
            name=entry.title,
        )

    @property
    def available(self) -> bool:
        # Entities stay available while the car is away; "online" says where it is.
        return True
