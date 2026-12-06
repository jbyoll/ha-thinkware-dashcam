"""The clip library on the NAS: catalogue scan, thumbnails and download ledger.

* ``Library.async_clips()`` scans ``media_dir`` and groups Front/Rear files of
  the same moment into one "clip" for the Dash Cam panel.
* Thumbnails are JPEGs made with ffmpeg in ``<media_dir>/.thumbs/``. The dot
  folder keeps them out of HA's Media browser.
* The ledger remembers every file ever downloaded, so a clip you delete from
  the NAS is not downloaded again while it is still on the camera.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import CATEGORIES, DOMAIN

_LOGGER = logging.getLogger(__name__)

# Same naming rule as the camera list (see api._NAME_RE), for files on disk.
_NAME_RE = re.compile(
    r"^(?P<prefix>[A-Z]+(?:_REC)?)_(?P<date>\d{8})_(?P<time>\d{6})_(?P<ch>[A-Z])"
    r"(?:_[^.]*)?\.(?P<ext>[A-Za-z0-9]+)$"
)
_VIDEO_EXT = {"mp4", "mov", "avi"}

THUMB_DIR = ".thumbs"
THUMB_WIDTH = 480
_SCAN_TTL = 60          # seconds a catalogue scan is reused for
_FFMPEG_TIMEOUT = 120   # seconds per thumbnail (4K HEVC on a Pi can be slow)

LEDGER_VERSION = 1


def category_for_prefix(prefix: str) -> str | None:
    """Filename prefix (EVT, PAK, ...) -> category key, or None."""
    for key, meta in CATEGORIES.items():
        if prefix in meta["prefixes"]:
            return key
    return None


def media_content_id(hass: HomeAssistant, path: str) -> str | None:
    """media-source id for a file under one of HA's media folders.

    HA keeps its media folders in ``hass.config.media_dirs`` ({"local": "/media"}
    by default). A file in one of them is ``media-source://media_source/<id>/<rel>``.
    """
    for source_id, base in hass.config.media_dirs.items():
        base = base.rstrip("/") + "/"
        if path.startswith(base):
            return f"media-source://media_source/{source_id}/{path[len(base):]}"
    return None


class Library:
    """Catalogue + thumbnails + ledger for one camera's media folder."""

    def __init__(self, hass: HomeAssistant, entry_id: str, media_dir: str) -> None:
        self.hass = hass
        self.entry_id = entry_id
        self.media_dir = media_dir
        self.thumb_dir = os.path.join(media_dir, THUMB_DIR)
        self._ledger_store: Store[dict[str, Any]] = Store(
            hass, LEDGER_VERSION, f"{DOMAIN}.{entry_id}.downloaded"
        )
        self.ledger: dict[str, dict[str, Any]] = {}  # filename -> details
        self._cache: list[dict[str, Any]] | None = None
        self._cache_time = 0.0
        self._thumb_queue: asyncio.Queue[str] = asyncio.Queue()
        self._thumb_task: asyncio.Task | None = None
        self._ffmpeg = shutil.which("ffmpeg")

    # --- ledger ----------------------------------------------------------------
    async def async_load(self) -> None:
        """Read the ledger from .storage."""
        self.ledger = (await self._ledger_store.async_load()) or {}

    def was_downloaded(self, name: str) -> bool:
        return name in self.ledger

    def record_download(self, name: str, path: str, size: int) -> None:
        """Remember a finished download, then refresh the catalogue and thumbs."""
        self.ledger[name] = {"path": path, "size": size, "at": time.time()}
        # Batch writes: a sync can finish many files in a row.
        self._ledger_store.async_delay_save(lambda: self.ledger, 10)
        self._cache = None
        self.queue_thumb(path)

    # --- catalogue -------------------------------------------------------------
    def _scan(self) -> list[dict[str, Any]]:
        """Walk the media folder (executor). One dict per downloaded file."""
        files: list[dict[str, Any]] = []
        # Only this car's category folders (Event, Parking Event...): a camera
        # set up before v0.5 saves into the top folder, next to other cars'.
        tops = [os.path.join(self.media_dir, m["folder"]) for m in CATEGORIES.values()]
        walks = (w for top in tops if os.path.isdir(top) for w in os.walk(top))
        for root, dirs, names in walks:
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in names:
                m = _NAME_RE.match(name)
                if not m or m["ext"].lower() not in _VIDEO_EXT:
                    continue  # *.part files and anything else
                category = category_for_prefix(m["prefix"])
                if category is None:
                    continue
                path = os.path.join(root, name)
                try:
                    size = os.path.getsize(path)
                    recorded = datetime.strptime(m["date"] + m["time"], "%Y%m%d%H%M%S")
                except (OSError, ValueError):
                    continue
                thumb = os.path.join(self.thumb_dir, _thumb_name(name))
                files.append(
                    {
                        "name": name,
                        "path": path,
                        "prefix": m["prefix"],
                        "channel": m["ch"],
                        "category": category,
                        "recorded": recorded,
                        "size": size,
                        "has_thumb": os.path.exists(thumb),
                    }
                )
        return files

    async def async_clips(self, force: bool = False) -> list[dict[str, Any]]:
        """Clips (Front/Rear grouped), newest first. Cached for a minute."""
        if (
            not force
            and self._cache is not None
            and time.monotonic() - self._cache_time < _SCAN_TTL
        ):
            return self._cache

        files = await self.hass.async_add_executor_job(self._scan)
        clips: dict[str, dict[str, Any]] = {}
        for f in files:
            # One clip = same prefix + same second; channels are its views.
            key = f"{f['prefix']}_{f['recorded']:%Y%m%d_%H%M%S}"
            clip = clips.setdefault(
                key,
                {
                    "id": key,
                    "category": f["category"],
                    "recorded": f["recorded"].isoformat(),
                    "size": 0,
                    "channels": {},
                },
            )
            clip["size"] += f["size"]
            clip["channels"][f["channel"]] = {
                "name": f["name"],
                "size": f["size"],
                "media_content_id": media_content_id(self.hass, f["path"]),
                "has_thumb": f["has_thumb"],
            }
            if not f["has_thumb"]:
                self.queue_thumb(f["path"])  # backfill (e.g. clips from v0.1)

        self._cache = sorted(clips.values(), key=lambda c: c["recorded"], reverse=True)
        self._cache_time = time.monotonic()
        return self._cache

    def thumb_path(self, name: str) -> str | None:
        """Absolute path of a thumbnail if it exists (name is validated)."""
        if not re.fullmatch(r"[A-Za-z0-9_]+\.jpg", name):
            return None
        path = os.path.join(self.thumb_dir, name)
        return path if os.path.isfile(path) else None

    # --- thumbnails ------------------------------------------------------------
    def queue_thumb(self, video_path: str) -> None:
        """Ask for a thumbnail; one ffmpeg runs at a time in the background."""
        if not self._ffmpeg:
            return
        self._thumb_queue.put_nowait(video_path)
        if self._thumb_task is None or self._thumb_task.done():
            self._thumb_task = self.hass.async_create_background_task(
                self._thumb_worker(), f"{DOMAIN} thumbnails"
            )

    async def _thumb_worker(self) -> None:
        seen: set[str] = set()
        while not self._thumb_queue.empty():
            src = self._thumb_queue.get_nowait()
            if src in seen:
                continue
            seen.add(src)
            out = os.path.join(self.thumb_dir, _thumb_name(os.path.basename(src)))
            if await self.hass.async_add_executor_job(os.path.exists, out):
                continue
            await self._make_thumb(src, out)
        self._cache = None  # pick up has_thumb on the next listing

    async def _make_thumb(self, src: str, out: str) -> None:
        """One JPEG frame, 2 s in (past the black first frame), 480 px wide."""
        await self.hass.async_add_executor_job(
            lambda: os.makedirs(self.thumb_dir, exist_ok=True)
        )
        tmp = out + ".part.jpg"
        cmd = [
            self._ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
            "-ss", "2", "-i", src, "-frames:v", "1",
            "-vf", f"scale={THUMB_WIDTH}:-2", "-q:v", "5", "-y", tmp,
        ]  # fmt: skip
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
            )
            try:
                _, err = await asyncio.wait_for(proc.communicate(), _FFMPEG_TIMEOUT)
            except TimeoutError:
                proc.kill()
                await proc.wait()
                _LOGGER.debug("Thumbnail timed out for %s", src)
                return
            if proc.returncode == 0:
                await self.hass.async_add_executor_job(os.replace, tmp, out)
            else:
                _LOGGER.debug("ffmpeg failed for %s: %s", src, err.decode(errors="replace")[-300:])
        except OSError as exc:
            _LOGGER.debug("ffmpeg could not run: %s", exc)
        finally:
            await self.hass.async_add_executor_job(_remove_quietly, tmp)

    async def async_shutdown(self) -> None:
        """Flush the ledger and stop making thumbnails."""
        await self._ledger_store.async_save(self.ledger)
        if self._thumb_task and not self._thumb_task.done():
            self._thumb_task.cancel()


def _thumb_name(video_name: str) -> str:
    """EVT_20261206_115250_F.MP4 -> EVT_20261206_115250_F.jpg"""
    return Path(video_name).stem + ".jpg"


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
