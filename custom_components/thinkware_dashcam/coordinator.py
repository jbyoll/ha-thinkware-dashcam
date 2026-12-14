"""Polls for the dash cam and syncs new recordings when it is reachable."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from base64 import b64decode, b64encode
from typing import Any
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .api import CamFile, ThinkwareClient, ThinkwareError, probe
from .const import (
    CATEGORIES,
    CONF_CATEGORIES,
    CONF_CHANNELS,
    CONF_FOLDER,
    CONF_HOST,
    CONF_INCIDENT_RETENTION_DAYS,
    CONF_MEDIA_DIR,
    CONF_NAME,
    CONF_ONEDRIVE_CATEGORIES,
    CONF_ONEDRIVE_ENTRY,
    CONF_RETENTION_DAYS,
    CONF_SCAN_INTERVAL,
    DEFAULT_CATEGORIES,
    DEFAULT_CHANNELS,
    DEFAULT_MEDIA_DIR,
    DEFAULT_ONEDRIVE_CATEGORIES,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EVENT_FILE_DOWNLOADED,
    INCIDENT_CATEGORIES,
    SIGNAL_NEW_CLIP,
    car_dir,
)
from .library import Library, media_content_id
from .uploader import OneDriveUploader
from .settings import SettingsError
from .settings import apply as apply_settings
from .settings import parse as parse_settings

_LOGGER = logging.getLogger(__name__)

# Status values shown by the "sync status" sensor.
STATUS_OFFLINE = "offline"
STATUS_IDLE = "idle"
STATUS_SYNCING = "syncing"
STATUS_ERROR = "error"


@dataclass
class SyncState:
    """Everything the entities display. Replaced in place, then pushed."""

    online: bool = False
    status: str = STATUS_OFFLINE
    model: str | None = None
    uuid: str | None = None
    pending: int = 0                       # files still to download this run
    current_file: str | None = None
    current_progress: int = 0              # percent of the current file
    last_download: datetime | None = None
    last_file: str | None = None
    last_sync_finished: datetime | None = None
    downloaded_session: int = 0            # files fetched since HA started
    last_error: str | None = None
    on_camera: dict[str, int] = field(default_factory=dict)  # counts by category
    # Progress of the current sync run (for the % / time-left sensors).
    run_total: int = 0                     # files to fetch in this run
    run_done: int = 0                      # files finished in this run
    progress: float | None = None          # overall % of this run
    speed: float | None = None             # MB/s averaged over this run
    eta: datetime | None = None            # estimated finish time
    # Camera settings (see settings.py): last values read, and changes
    # waiting for the camera to be reachable.
    settings: dict[str, int] = field(default_factory=dict)
    settings_read: datetime | None = None
    settings_pending: dict[str, int] = field(default_factory=dict)
    settings_error: str | None = None


def category_for(cam_file: CamFile) -> str | None:
    """Map a filename prefix to one of our category keys."""
    for key, meta in CATEGORIES.items():
        if cam_file.prefix in meta["prefixes"]:
            return key
    return None


class ThinkwareCoordinator(DataUpdateCoordinator[SyncState]):
    """Checks reachability on a timer; runs a background sync when online."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.entry = entry
        opts = {**entry.data, **entry.options}
        self.host: str = opts[CONF_HOST]
        # The NAS folder chosen in setup (must exist) and this car's own
        # subfolder in it, created on the first sync.
        self.base_dir: str = opts.get(CONF_MEDIA_DIR, DEFAULT_MEDIA_DIR)
        self.media_dir: str = car_dir(self.base_dir, entry.data.get(CONF_FOLDER))
        self.categories: list[str] = opts.get(CONF_CATEGORIES, DEFAULT_CATEGORIES)
        self.channels: list[str] = opts.get(CONF_CHANNELS, DEFAULT_CHANNELS)
        interval = int(opts.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
        # Days to keep clips (0 = forever); incident clips have their own value.
        # Entries set up before v0.8 have no value stored: they keep
        # everything until the user saves Configure once (which shows the
        # 90-day default), so an update never deletes footage by itself.
        self.retention_days = int(opts.get(CONF_RETENTION_DAYS, 0))
        self.incident_retention_days = int(opts.get(CONF_INCIDENT_RETENTION_DAYS, 0))
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=interval),
            config_entry=entry,
        )
        self.state = SyncState()
        self._sync_task: asyncio.Task | None = None
        self.skip_reload = False  # set when we update the entry ourselves
        # Last setup.cfg read from the camera, kept so settings show while away.
        self._cfg: bytes | None = None
        self._cfg_store: Store[dict[str, Any]] = Store(
            hass, 1, f"{DOMAIN}.{entry.entry_id}.settings"
        )
        # Catalogue, thumbnails and the "already downloaded" ledger.
        self.library = Library(hass, entry.entry_id, self.media_dir)
        # Optional off-site copy to OneDrive (None when not set up).
        self.uploader: OneDriveUploader | None = None
        if onedrive_entry := opts.get(CONF_ONEDRIVE_ENTRY):
            self.uploader = OneDriveUploader(
                hass,
                self.library,
                onedrive_entry,
                opts.get(CONF_ONEDRIVE_CATEGORIES, DEFAULT_ONEDRIVE_CATEGORIES),
                entry.data.get(CONF_FOLDER) or entry.data.get(CONF_NAME) or entry.title,
                self._push,
            )

    # --- NAS folder ----------------------------------------------------------
    @property
    def media_issue_id(self) -> str:
        """Repairs issue shown while this car's NAS folder is missing."""
        return f"media_dir_missing_{self.entry.entry_id}"

    async def async_check_media_dir(self, _now: Any = None) -> bool:
        """Is the NAS folder there? Show or clear the Repairs warning.

        Runs at setup, every few minutes and before each sync. A missing
        folder usually means the network storage is not mounted (after a
        restore or a NAS outage). Clips are never written to Home Assistant's
        own disk instead, so the warning tells the user why nothing syncs.
        isdir touches the disk, so it runs in a worker thread.
        """
        there = await self.hass.async_add_executor_job(os.path.isdir, self.base_dir)
        if there:
            ir.async_delete_issue(self.hass, DOMAIN, self.media_issue_id)
        else:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                self.media_issue_id,
                is_fixable=False,
                is_persistent=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key="media_dir_missing",
                translation_placeholders={
                    "car": self.entry.title,
                    "folder": self.base_dir,
                },
            )
        return there

    # --- polling -------------------------------------------------------------
    async def _async_update_data(self) -> SyncState:
        """Called every scan interval: is the cam home? If so, kick off a sync."""
        if self.syncing:
            return self.state  # the running sync owns the connection

        online = await probe(self.host)
        self.state.online = online
        if not online:
            self.state.status = STATUS_OFFLINE
            return self.state

        if self.state.status == STATUS_OFFLINE:
            self.state.status = STATUS_IDLE
        self.start_sync()
        return self.state

    @property
    def syncing(self) -> bool:
        return self._sync_task is not None and not self._sync_task.done()

    def start_sync(self) -> None:
        """Start a background sync unless one is already running."""
        if self.syncing:
            return
        self._sync_task = self.entry.async_create_background_task(
            self.hass, self._async_sync(), f"{DOMAIN} sync {self.host}"
        )

    async def async_shutdown(self) -> None:
        """Cancel any running sync when the entry unloads."""
        if self._sync_task and not self._sync_task.done():
            self._sync_task.cancel()
            try:
                await self._sync_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        if self.uploader:
            await self.uploader.async_shutdown()
        await self.library.async_shutdown()
        await super().async_shutdown()

    # --- retention -------------------------------------------------------------
    def retention_cutoffs(self) -> dict[str, datetime]:
        """Category -> clips recorded before this are expired.

        Filenames carry the camera's local time, so compare in HA's local
        time. Categories set to keep forever are left out.
        """
        now = dt_util.now().replace(tzinfo=None)
        cutoffs: dict[str, datetime] = {}
        for category in CATEGORIES:
            days = (
                self.incident_retention_days
                if category in INCIDENT_CATEGORIES
                else self.retention_days
            )
            if days > 0:
                cutoffs[category] = now - timedelta(days=days)
        return cutoffs

    async def async_purge_old_clips(self, _now: Any = None) -> None:
        """Delete clips past their retention period (timer, setup, after sync)."""
        try:
            await self.library.async_purge(self.retention_cutoffs())
        except OSError as err:  # NAS away: try again next time
            _LOGGER.warning("Retention clean-up failed: %s", err)

    # --- sync ----------------------------------------------------------------
    def _dest_path(self, cam_file: CamFile, category: str) -> str:
        """NAS layout: <media_dir>/<Car>/<Category>/<YYYY-MM-DD>/<original name>."""
        return os.path.join(
            self.media_dir,
            CATEGORIES[category]["folder"],
            cam_file.recorded.strftime("%Y-%m-%d"),
            cam_file.name,
        )

    # --- camera settings ---------------------------------------------------------
    async def async_load_settings(self) -> None:
        """Last known settings from .storage (shown while the car is away)."""
        data = await self._cfg_store.async_load() or {}
        if cfg := data.get("cfg"):
            try:
                self._cfg = b64decode(cfg)
                self.state.settings = parse_settings(self._cfg)
                self.state.settings_read = dt_util.parse_datetime(data.get("read") or "")
            except (SettingsError, ValueError):
                self._cfg = None

    async def async_set_setting(self, key: str, value: int) -> None:
        """Queue a settings change; applied as soon as the camera is reachable."""
        self.state.settings_pending[key] = value
        self._push()
        if not self.syncing:
            # Camera home and idle: connect now (a sync applies it first).
            if await probe(self.host):
                self.start_sync()

    async def _sync_settings(self, client: ThinkwareClient) -> None:
        """Read setup.cfg; write queued changes; read back to confirm."""
        state = self.state
        try:
            cfg = await client.read_settings()
            if state.settings_pending:
                changes = dict(state.settings_pending)
                new = apply_settings(cfg, changes)
                if new != cfg:
                    _LOGGER.info("Writing camera settings: %s", changes)
                    await client.write_settings(new)
                    cfg = await client.read_settings()
                actual = parse_settings(cfg)
                failed = {k: v for k, v in changes.items() if actual.get(k) != v}
                for key in changes:
                    state.settings_pending.pop(key, None)
                if failed:
                    raise SettingsError(f"camera did not keep {failed}")
            state.settings = parse_settings(cfg)
            state.settings_read = dt_util.utcnow()
            state.settings_error = None
            self._cfg = cfg
            self._cfg_store.async_delay_save(
                lambda: {"cfg": b64encode(self._cfg or b"").decode(), "read": state.settings_read.isoformat()},
                5,
            )
        except SettingsError as err:
            # Unknown model / layout or rejected change: never retry blindly.
            _LOGGER.warning("Camera settings: %s", err)
            state.settings_error = str(err)
            state.settings_pending.clear()
        self._push()

    def _remember_identity(self, model: str | None, uuid: str | None) -> None:
        """First contact with a camera added while away: save model + uuid."""
        entry = self.entry
        updates: dict = {}
        if model and entry.data.get("model") != model:
            updates["data"] = {**entry.data, "model": model}
        if uuid and entry.unique_id != uuid:
            # Only if no other entry already claims this camera.
            taken = any(
                e.unique_id == uuid
                for e in self.hass.config_entries.async_entries(DOMAIN)
                if e.entry_id != entry.entry_id
            )
            if not taken:
                updates["unique_id"] = uuid
        if not updates:
            return
        self.skip_reload = True  # our own data change must not restart the sync
        self.hass.config_entries.async_update_entry(entry, **updates)
        if model:
            dev_reg = dr.async_get(self.hass)
            device = dev_reg.async_get_device_by_identifier(
                (DOMAIN, entry.entry_id), entry.entry_id
            )
            if device:
                dev_reg.async_update_device(device.id, model=model)

    def _update_run_stats(self, run: "_RunMeter") -> None:
        """Overall %, speed and finish-time estimate for this run."""
        state = self.state
        if not state.run_total:
            return
        # Values are rounded so the sensors only change when it matters:
        # each change is a state write (recorder + Activity log).
        state.progress = round(
            100 * (state.run_done + run.current_fraction) / state.run_total
        )
        speed = run.bytes_per_second
        if speed:
            mbps = round(speed / 1e6, 1)
            # Ignore +/-0.1 MB/s jitter.
            if state.speed is None or abs(mbps - state.speed) >= 0.2:
                state.speed = mbps
        remaining = run.remaining_bytes(state.pending)
        if speed and remaining is not None:
            left = remaining / speed
            eta = (dt_util.utcnow() + timedelta(seconds=left)).replace(second=0, microsecond=0)
            # Front (~70 MB) and rear (~20 MB) clips alternate, so the raw
            # estimate wobbles: only move it by 5 min or 5 % of the time left.
            threshold = max(300, 0.05 * left)
            if state.eta is None or abs((eta - state.eta).total_seconds()) >= threshold:
                state.eta = eta

    def _push(self) -> None:
        """Send the current state to entities."""
        self.async_set_updated_data(self.state)

    async def _async_sync(self) -> None:
        """Connect, list wanted files, download every one not yet on the NAS."""
        state = self.state
        state.status = STATUS_SYNCING
        state.last_error = None
        self._push()
        try:
            if not await self.async_check_media_dir():
                raise ThinkwareError(
                    f"Media folder {self.base_dir} does not exist. Add the NAS "
                    "share under Settings > System > Storage (usage: Media)."
                )
            await self.hass.async_add_executor_job(
                lambda: os.makedirs(self.media_dir, exist_ok=True)
            )
            async with ThinkwareClient(self.host) as client:
                state.model, state.uuid = client.model, client.uuid
                self._remember_identity(client.model, client.uuid)
                await self._sync_settings(client)
                list_types = {CATEGORIES[c]["type"] for c in self.categories}
                files = await client.list_files(list_types)

                # Keep wanted categories/channels; count what is on the card.
                wanted: list[tuple[CamFile, str]] = []
                counts: dict[str, int] = {}
                for cam_file in files:
                    cat = category_for(cam_file)
                    if cat is None:
                        continue
                    counts[cat] = counts.get(cat, 0) + 1
                    if cat in self.categories and cam_file.channel in self.channels:
                        wanted.append((cam_file, cat))
                state.on_camera = counts

                # Skip anything downloaded before (ledger, so clips you delete
                # from the NAS stay deleted) or already on the NAS.
                # Clips already past the retention period aren't fetched at all.
                cutoffs = self.retention_cutoffs()

                def missing() -> list[tuple[CamFile, str, str]]:
                    out = []
                    for cam_file, cat in wanted:
                        if self.library.was_downloaded(cam_file.name):
                            continue
                        if cat in cutoffs and cam_file.recorded < cutoffs[cat]:
                            continue
                        dest = self._dest_path(cam_file, cat)
                        if not os.path.exists(dest):
                            out.append((cam_file, cat, dest))
                    return out

                todo = await self.hass.async_add_executor_job(missing)
                # Most important category first, newest clip first within it,
                # so a short stay at home still captures the latest incidents.
                todo.sort(
                    key=lambda t: (
                        CATEGORIES[t[1]]["priority"],
                        -t[0].recorded.timestamp(),
                        t[0].name,
                    )
                )
                state.pending = len(todo)
                state.run_total, state.run_done = len(todo), 0
                state.progress = 0.0 if todo else None
                state.speed = state.eta = None
                run = _RunMeter()
                self._push()
                _LOGGER.info("Thinkware sync: %d new file(s) to download", len(todo))

                for cam_file, cat, dest in todo:
                    state.current_file = cam_file.name
                    state.current_progress = 0
                    self._push()

                    def progress(done: int, total: int) -> None:
                        pct = int(done * 100 / total) if total else 100
                        run.update(done, total)
                        # Only push on whole-10% steps to avoid state spam.
                        if pct // 10 != state.current_progress // 10:
                            state.current_progress = pct
                            self._update_run_stats(run)
                            self._push()

                    size = await client.download(
                        cam_file, dest, self.hass.async_add_executor_job, progress
                    )
                    state.pending -= 1
                    state.run_done += 1
                    run.file_done(size)
                    self._update_run_stats(run)
                    state.downloaded_session += 1
                    state.last_download = dt_util.utcnow()
                    state.last_file = dest
                    self.library.record_download(cam_file.name, dest, size)
                    if self.uploader:
                        self.uploader.kick()  # copy it off-site straight away
                    details = {
                        "path": dest,
                        "name": cam_file.name,
                        "category": cat,
                        "channel": cam_file.channel,
                        "recorded": cam_file.recorded.isoformat(),
                        "size": size,
                        "media_content_id": media_content_id(self.hass, dest),
                    }
                    # Bus event for automations + the event entity (logbook).
                    self.hass.bus.async_fire(EVENT_FILE_DOWNLOADED, details)
                    async_dispatcher_send(
                        self.hass, SIGNAL_NEW_CLIP.format(self.entry.entry_id), details
                    )
                    self._push()
                    # Settings changed while syncing are applied between files.
                    if state.settings_pending:
                        await self._sync_settings(client)

            state.status = STATUS_IDLE
            state.last_sync_finished = dt_util.utcnow()
            await self.async_purge_old_clips()
            state.progress = 100.0 if state.run_total else None
            state.eta = None
        except asyncio.CancelledError:
            state.status = STATUS_IDLE
            raise
        except (ThinkwareError, OSError) as err:
            # Most often the car has driven off mid-sync; next poll retries.
            _LOGGER.warning("Thinkware sync stopped: %s", err)
            state.last_error = str(err)
            state.online = await probe(self.host)
            state.status = STATUS_ERROR if state.online else STATUS_OFFLINE
        finally:
            state.current_file = None
            state.current_progress = 0
            self._push()


class _RunMeter:
    """Bytes and timing of one sync run, for speed and time-left estimates.

    File sizes are only known once each download starts, so the remaining
    bytes are estimated from the average size of files seen so far.
    """

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.done_bytes = 0          # completed files
        self.cur_done = 0            # bytes of the file in progress
        self.cur_total = 0
        self.sizes: list[int] = []   # sizes of files seen (done or current)

    def update(self, done: int, total: int) -> None:
        self.cur_done, self.cur_total = done, total

    def file_done(self, size: int) -> None:
        self.done_bytes += size
        self.sizes.append(size)
        self.cur_done = self.cur_total = 0

    @property
    def current_fraction(self) -> float:
        return self.cur_done / self.cur_total if self.cur_total else 0.0

    @property
    def bytes_per_second(self) -> float | None:
        elapsed = time.monotonic() - self.started
        moved = self.done_bytes + self.cur_done
        return moved / elapsed if elapsed > 5 and moved else None

    def remaining_bytes(self, pending: int) -> float | None:
        """Rest of the current file + average size x files still queued."""
        # Average over finished files once there are a few (steadier than
        # counting the file in progress, which flips between front and rear).
        known = self.sizes if len(self.sizes) >= 4 else self.sizes + (
            [self.cur_total] if self.cur_total else []
        )
        if not known:
            return None
        avg = sum(known) / len(known)
        in_progress = self.cur_total - self.cur_done
        queued = pending - (1 if self.cur_total else 0)
        return in_progress + max(queued, 0) * avg

