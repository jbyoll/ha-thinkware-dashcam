"""Thinkware Dash Cam Sync: auto-download recordings when the car is home."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import ThinkwareCoordinator
from .panel import async_register_panel, async_remove_panel, async_setup_api

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.DEVICE_TRACKER,
    Platform.EVENT,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

# Set up from the UI only (no YAML).
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type ThinkwareConfigEntry = ConfigEntry[ThinkwareCoordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Domain-wide: panel files, thumbnail view and WebSocket API."""
    await async_setup_api(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ThinkwareConfigEntry) -> bool:
    """Create the coordinator, the entity platforms and the sidebar panel."""
    coordinator = ThinkwareCoordinator(hass, entry)
    await coordinator.library.async_load()  # "already downloaded" ledger
    await coordinator.async_load_settings()  # last camera settings read
    # Don't fail setup when the car is away: the first refresh just reports
    # "offline" and polling keeps going.
    await coordinator.async_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_register_panel(hass)
    # Index clips in the background: backfills thumbnails/telemetry and
    # sets the car's last GPS position.
    entry.async_create_background_task(
        hass, coordinator.library.async_clips(force=True), "thinkware_dashcam index"
    )
    # Options changes (folder, categories...) take effect via a reload.
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ThinkwareConfigEntry) -> bool:
    """Stop any running sync, remove entities, and the panel with the last camera."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_shutdown()
        others = [
            e
            for e in hass.config_entries.async_loaded_entries(DOMAIN)
            if e.entry_id != entry.entry_id
        ]
        if not others:
            async_remove_panel(hass)
    return unloaded


async def _async_reload(hass: HomeAssistant, entry: ThinkwareConfigEntry) -> None:
    """Reload after an options change (not after the coordinator saved the uuid)."""
    coordinator = entry.runtime_data
    if coordinator.skip_reload:
        coordinator.skip_reload = False
        return
    await hass.config_entries.async_reload(entry.entry_id)
