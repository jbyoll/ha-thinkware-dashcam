"""Connectivity sensor: on when the dash cam is reachable on the home network."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ThinkwareConfigEntry
from .entity import ThinkwareEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThinkwareConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([ThinkwareOnline(entry.runtime_data, "online")])


class ThinkwareOnline(ThinkwareEntity, BinarySensorEntity):
    """True while the camera answers on its command port (car is home)."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    @property
    def is_on(self) -> bool:
        return self.coordinator.state.online
