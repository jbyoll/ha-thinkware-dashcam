"""Thinkware Dash Cam: auto-download recordings when the car is home."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import ThinkwareCoordinator

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SENSOR]

type ThinkwareConfigEntry = ConfigEntry[ThinkwareCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: ThinkwareConfigEntry) -> bool:
    """Create the coordinator and the entity platforms."""
    coordinator = ThinkwareCoordinator(hass, entry)
    # Don't fail setup when the car is away: the first refresh just reports
    # "offline" and polling keeps going.
    await coordinator.async_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Options changes (folder, categories...) take effect via a reload.
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ThinkwareConfigEntry) -> bool:
    """Stop any running sync and remove entities."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_shutdown()
    return unloaded


async def _async_reload(hass: HomeAssistant, entry: ThinkwareConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
