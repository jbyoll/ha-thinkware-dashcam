"""Optional copy of clips to OneDrive, through Home Assistant's own OneDrive
integration (its ``onedrive.upload`` action).

Clips are always saved to the local folder first; this only adds an
off-site copy. Which clips are copied is set under Configure (Event, SOS
and Manual by default: continuous footage is several GB a day).

* The download ledger records each upload (``"onedrive": <time>``), so
  nothing is uploaded twice and pending uploads survive a restart.
* Turning the option on also uploads clips already in the local folder.
* Uploads run one at a time. A failure is retried twice, 30 s apart; if it
  still fails (no internet, OneDrive signed out)
  the queue waits and retries every ``RETRY_MINUTES``.
* Files are placed in OneDrive under ``Apps/Home Assistant/<folder>/``
  (the only place HA's integration may write), e.g.
  ``Apps/Home Assistant/Dash Cam/Audi/Event/2026-12-06/EVT_..._F.MP4``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Callable
from datetime import datetime

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceNotFound

from .const import CATEGORIES, ONEDRIVE_ROOT
from .library import Library, category_for_prefix, parse_name

_LOGGER = logging.getLogger(__name__)

RETRY_MINUTES = 15
# A failed upload is tried again this many times, this far apart, before the
# queue waits RETRY_MINUTES (OneDrive has brief one-off failures).
QUICK_RETRIES = 2
QUICK_RETRY_SECONDS = 30
# HA's OneDrive action reads the whole file into memory and refuses files
# over 250 MB (its CONTENT_SIZE_LIMIT).
MAX_UPLOAD_BYTES = 250 * 1024 * 1024
LEDGER_KEY = "onedrive"
SKIPPED_TOO_LARGE = "too_large"


class OneDriveUploader:
    """Queue + worker that copies downloaded clips to OneDrive."""

    def __init__(
        self,
        hass: HomeAssistant,
        library: Library,
        onedrive_entry_id: str,
        categories: list[str],
        car_folder: str,
        on_change: Callable[[], None],
    ) -> None:
        self.hass = hass
        self.library = library
        self.onedrive_entry_id = onedrive_entry_id
        self.categories = set(categories)
        self.car_folder = car_folder
        self._on_change = on_change  # tell entities the counts changed
        self._task: asyncio.Task | None = None
        self.pending = 0
        self.last_error: str | None = None
        self.last_upload: datetime | None = None

    # --- what still needs uploading -------------------------------------------
    def _wanted(self) -> list[tuple[str, str, str]]:
        """(name, path, category) of local clips not yet uploaded (executor)."""
        out = []
        for name, info in list(self.library.ledger.items()):
            if LEDGER_KEY in info:
                continue  # uploaded, or skipped for good
            parsed = parse_name(name)
            if parsed is None:
                continue
            category = category_for_prefix(parsed["prefix"])
            if category not in self.categories:
                continue
            path = info.get("path")
            if path and os.path.isfile(path):  # retention may have removed it
                out.append((name, path, category, parsed["recorded"]))
        # Most important category first, newest first (same as downloads).
        out.sort(key=lambda t: (CATEGORIES[t[2]]["priority"], -t[3].timestamp()))
        return [(name, path, category) for name, path, category, _ in out]

    def _destination(self, name: str, category: str) -> str:
        """OneDrive folder for one clip, inside HA's app folder."""
        day = parse_name(name)["recorded"].strftime("%Y-%m-%d")
        return "/".join(
            (ONEDRIVE_ROOT, self.car_folder, CATEGORIES[category]["folder"], day)
        )

    # --- worker ----------------------------------------------------------------
    def kick(self, _now: object = None) -> None:
        """Start the worker unless it is already running (timer, new clip)."""
        if self._task is None or self._task.done():
            self._task = self.hass.async_create_background_task(
                self._run(), "thinkware_dashcam onedrive upload"
            )

    async def _run(self) -> None:
        todo = await self.hass.async_add_executor_job(self._wanted)
        self.pending = len(todo)
        self._on_change()
        for name, path, category in todo:
            size = await self.hass.async_add_executor_job(os.path.getsize, path)
            if size > MAX_UPLOAD_BYTES:
                _LOGGER.warning(
                    "Not uploading %s to OneDrive: %.0f MB is over the 250 MB limit",
                    name, size / 1e6,
                )  # fmt: skip
                self.library.mark(name, LEDGER_KEY, SKIPPED_TOO_LARGE)
            else:
                err = await self._upload(name, path, category)
                if err is not None:
                    # Still failing after the quick retries (offline, signed
                    # out, OneDrive removed): wait for the next retry instead
                    # of hammering it file after file.
                    self.last_error = str(err) or type(err).__name__
                    _LOGGER.warning(
                        "OneDrive upload of %s failed, retrying in %d min: %s",
                        name, RETRY_MINUTES, self.last_error,
                    )  # fmt: skip
                    self._on_change()
                    return
                self.library.mark(name, LEDGER_KEY, time.time())
                self.last_upload = datetime.now().astimezone()
                self.last_error = None
            self.pending -= 1
            self._on_change()

    async def _upload(self, name: str, path: str, category: str) -> Exception | None:
        """Upload one clip; returns the last error, or None on success.

        OneDrive sometimes fails a single request with a bare "UnknownError"
        that works when tried again, so a failure is retried a few times
        after a short pause before the queue falls back to RETRY_MINUTES.
        """
        last: Exception | None = None
        for attempt in range(QUICK_RETRIES + 1):
            if attempt:
                await asyncio.sleep(QUICK_RETRY_SECONDS)
            try:
                await self.hass.services.async_call(
                    "onedrive",
                    "upload",
                    {
                        "config_entry_id": self.onedrive_entry_id,
                        "filename": [path],
                        "destination_folder": self._destination(name, category),
                    },
                    blocking=True,
                )
            except ServiceNotFound as err:
                return err  # OneDrive integration not loaded: no point retrying now
            except (HomeAssistantError, OSError) as err:
                last = err
                _LOGGER.debug(
                    "OneDrive upload of %s failed (try %d): %s", name, attempt + 1, err
                )
            else:
                return None
        return last

    async def async_shutdown(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
