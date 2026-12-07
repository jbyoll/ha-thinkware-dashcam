"""Sync status, queue length and last-download sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import PERCENTAGE, UnitOfDataRate
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ThinkwareConfigEntry
from .coordinator import (
    STATUS_ERROR,
    STATUS_IDLE,
    STATUS_OFFLINE,
    STATUS_SYNCING,
    SyncState,
)
from .entity import ThinkwareEntity


@dataclass(frozen=True, kw_only=True)
class ThinkwareSensorDescription(SensorEntityDescription):
    """Adds getters for the value and extra attributes."""

    value: Callable[[SyncState], Any]
    attrs: Callable[[SyncState], dict[str, Any]] = lambda s: {}


SENSORS: tuple[ThinkwareSensorDescription, ...] = (
    ThinkwareSensorDescription(
        key="sync_status",
        device_class=SensorDeviceClass.ENUM,
        options=[STATUS_OFFLINE, STATUS_IDLE, STATUS_SYNCING, STATUS_ERROR],
        value=lambda s: s.status,
        attrs=lambda s: {
            "current_file": s.current_file,
            "current_progress": s.current_progress,
            "last_error": s.last_error,
            "last_sync_finished": s.last_sync_finished,
            "downloaded_since_restart": s.downloaded_session,
            "files_on_camera": s.on_camera,
        },
    ),
    ThinkwareSensorDescription(
        key="pending",
        native_unit_of_measurement="files",
        value=lambda s: s.pending,
    ),
    ThinkwareSensorDescription(
        key="sync_progress",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        value=lambda s: s.progress,
        attrs=lambda s: {"files_done": s.run_done, "files_total": s.run_total},
    ),
    ThinkwareSensorDescription(
        key="sync_eta",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda s: s.eta,
    ),
    ThinkwareSensorDescription(
        key="download_speed",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        suggested_display_precision=1,
        value=lambda s: s.speed,
    ),
    ThinkwareSensorDescription(
        key="last_download",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda s: s.last_download,
        attrs=lambda s: {"path": s.last_file},
    ),
)


# Only added when the OneDrive copy is turned on. Reads the uploader, not
# SyncState, hence its own small class below.
ONEDRIVE_PENDING = SensorEntityDescription(
    key="onedrive_pending",
    native_unit_of_measurement="files",
    icon="mdi:microsoft-onedrive",
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThinkwareConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [ThinkwareSensor(coordinator, d) for d in SENSORS]
    if coordinator.uploader:
        entities.append(OneDrivePendingSensor(coordinator, ONEDRIVE_PENDING))
    async_add_entities(entities)


class ThinkwareSensor(ThinkwareEntity, SensorEntity):
    """Generic sensor driven by a description."""

    entity_description: ThinkwareSensorDescription

    def __init__(self, coordinator, description: ThinkwareSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self):
        return self.entity_description.value(self.coordinator.state)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.entity_description.attrs(self.coordinator.state)


class OneDrivePendingSensor(ThinkwareEntity, SensorEntity):
    """Clips still waiting to be copied to OneDrive."""

    def __init__(self, coordinator, description: SensorEntityDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> int:
        return self.coordinator.uploader.pending

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        up = self.coordinator.uploader
        return {"last_upload": up.last_upload, "last_error": up.last_error}
