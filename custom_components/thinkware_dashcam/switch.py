"""Camera on/off settings (voice recording, speed stamp, LEDs...)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ThinkwareConfigEntry
from .setting_entity import ThinkwareSettingEntity
from .settings import SETTINGS


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThinkwareConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities(
        ThinkwareSettingSwitch(entry.runtime_data, s) for s in SETTINGS if s.kind == "switch"
    )


class ThinkwareSettingSwitch(ThinkwareSettingEntity, SwitchEntity):
    """1 = on, 0 = off (as in the app's settings page)."""

    @property
    def is_on(self) -> bool | None:
        value = self.raw_value
        return None if value is None else bool(value)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_setting(self.setting.key, 1)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_setting(self.setting.key, 0)
