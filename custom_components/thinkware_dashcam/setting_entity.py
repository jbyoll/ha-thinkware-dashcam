"""Base for camera-setting entities (select / switch).

Values come from the camera's setup.cfg (last read, kept while the car is
away). A change is queued and written the next time the camera is reachable;
until then the entity shows the new value with ``pending: true``.
"""

from __future__ import annotations

from typing import Any

from homeassistant.const import EntityCategory

from .entity import ThinkwareEntity
from .settings import Setting


class ThinkwareSettingEntity(ThinkwareEntity):
    """Shared state handling for one setup.cfg value."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, setting: Setting) -> None:
        super().__init__(coordinator, f"setting_{setting.key}")
        self.setting = setting
        self._attr_translation_key = setting.key
        self._attr_icon = setting.icon

    @property
    def raw_value(self) -> int | None:
        """Pending change if any, else the last value read from the camera."""
        st = self.coordinator.state
        if self.setting.key in st.settings_pending:
            return st.settings_pending[self.setting.key]
        return st.settings.get(self.setting.key)

    @property
    def available(self) -> bool:
        # Unknown until the camera has been read once.
        return self.setting.key in self.coordinator.state.settings

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.coordinator.state
        return {
            "pending": self.setting.key in st.settings_pending,
            "last_read": st.settings_read,
            "error": st.settings_error,
        }
