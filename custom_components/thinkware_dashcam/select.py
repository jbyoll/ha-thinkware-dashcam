"""Camera settings with a list of choices (sensitivity, parking mode...)."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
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
        ThinkwareSettingSelect(entry.runtime_data, s) for s in SETTINGS if s.kind == "select"
    )


class ThinkwareSettingSelect(ThinkwareSettingEntity, SelectEntity):
    """One choice setting; option labels as in the Thinkware app."""

    def __init__(self, coordinator, setting) -> None:
        super().__init__(coordinator, setting)
        self._attr_options = list(setting.options.values())

    @property
    def current_option(self) -> str | None:
        return self.setting.options.get(self.raw_value)

    async def async_select_option(self, option: str) -> None:
        value = next(v for v, label in self.setting.options.items() if label == option)
        await self.coordinator.async_set_setting(self.setting.key, value)
