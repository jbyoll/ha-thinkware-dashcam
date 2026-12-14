"""Thinkware Dash Cam Sync: auto-download recordings when the car is home."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, MEDIA_CHECK_MINUTES, RETENTION_CHECK_HOURS
from .coordinator import ThinkwareCoordinator
from .panel import async_register_panel, async_remove_panel, async_setup_api
from .uploader import RETRY_MINUTES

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
    # Warn in Repairs if the NAS folder is missing (not mounted), now and
    # every few minutes; the warning clears itself once the folder is back.
    await coordinator.async_check_media_dir()
    entry.async_on_unload(
        async_track_time_interval(
            hass,
            coordinator.async_check_media_dir,
            timedelta(minutes=MEDIA_CHECK_MINUTES),
            name="thinkware_dashcam media folder",
        )
    )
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
    # Retention: delete clips past their keep period now and every few hours.
    entry.async_create_background_task(
        hass, coordinator.async_purge_old_clips(), "thinkware_dashcam retention"
    )
    entry.async_on_unload(
        async_track_time_interval(
            hass,
            coordinator.async_purge_old_clips,
            timedelta(hours=RETENTION_CHECK_HOURS),
            name="thinkware_dashcam retention",
        )
    )
    # OneDrive copy: upload what's waiting now, then retry failures regularly.
    if coordinator.uploader:
        coordinator.uploader.kick()
        entry.async_on_unload(
            async_track_time_interval(
                hass,
                coordinator.uploader.kick,
                timedelta(minutes=RETRY_MINUTES),
                name="thinkware_dashcam onedrive",
            )
        )
    # Options changes (folder, categories...) take effect via a reload.
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ThinkwareConfigEntry) -> bool:
    """Stop any running sync, remove entities, and the panel with the last camera."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_shutdown()
        # A warning about a car that is no longer set up would never clear.
        ir.async_delete_issue(hass, DOMAIN, entry.runtime_data.media_issue_id)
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
