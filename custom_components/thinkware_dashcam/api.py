"""Async client for the Thinkware dash cam's local Wi-Fi protocol.

Protocol notes (from static analysis of the THINKWARE DASH CAM LINK app and
verified against a U1000 Plus on firmware 1.00.02):

* Command socket: TCP 7878. Messages are bare UTF-8 JSON objects written back
  to back with no length prefix or delimiter, e.g.
  ``{"token": 1, "msg_id": 2052}``. Replies carry the same ``msg_id`` and an
  ``rval`` (>= 0 means success). The cam can also push unsolicited
  notifications (``msg_id`` 7).
* Data socket: TCP 8787. After GET_FILE (1285) the reply gives ``size`` and the
  raw file bytes stream down this socket, followed by a ``msg_id`` 7
  ``get_file_complete`` notification carrying the camera's md5 of the file.
* There is no authentication: START_SESSION (257) with token 0 returns the
  session token used for everything after.

SAFETY: the same protocol can delete files, format the SD card, change Wi-Fi
settings and flash firmware. This client refuses to send anything outside a
small read-only allow-list (see ``_check_allowed``), so a bug here can never
damage the camera or its recordings.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from .settings import CFG_READ_PATH, CFG_WRITE_PATH
from .const import CMD_PORT, DATA_PORT

_LOGGER = logging.getLogger(__name__)

# --- Message ids --------------------------------------------------------------
MSG_NOTIFICATION = 7       # cam -> app push (e.g. get_file_complete)
MSG_START_SESSION = 257
MSG_STOP_SESSION = 258
MSG_SET_CLIENT_INFO = 261  # tells the cam which IP to stream file data to
MSG_GET_FILE = 1285
MSG_CANCEL_GET_FILE = 1287
MSG_GET_STATUS = 2050      # string param picks what to report (see below)
MSG_KEEPALIVE = 2051
MSG_DEVICE_INFO = 2052
MSG_PUT_FILE = 1286        # upload: ONLY the settings file (see below)
MSG_SET_STATUS = 2049      # ONLY "cfg_set;" (apply uploaded settings)

# Only these message ids may ever be sent.
_ALLOWED_MSG_IDS = {
    MSG_START_SESSION, MSG_STOP_SESSION, MSG_SET_CLIENT_INFO, MSG_GET_FILE,
    MSG_CANCEL_GET_FILE, MSG_GET_STATUS, MSG_KEEPALIVE, MSG_DEVICE_INFO,
    MSG_PUT_FILE, MSG_SET_STATUS,
}
# PUT_FILE may only write the settings scratch file the app itself uses;
# firmware uploads go elsewhere and stay impossible.
_ALLOWED_PUT_PATHS = {CFG_WRITE_PATH}
# SET_STATUS may only apply settings. Delete ("delfile_index;"), format,
# resets, Wi-Fi, firmware and the rest stay blocked.
_ALLOWED_SET_STATUS = {"cfg_set;"}
# GET_STATUS params that only read state. "filelist;<flags>" makes the cam
# (re)write /tmp/FL0/list.txt, which is a RAM-disk scratch file, not the card.
_ALLOWED_STATUS_PREFIXES = ("filelist;", "device", "space", "system", "curr_ssid")

# The cam's SD card is mounted here; list entries look like
# "C:\cont_rec\REC_20261206_115800_R.MP4".
_SD_ROOT = "/tmp/SD0"
_LIST_FILE = "/tmp/FL0/list.txt"

# REC_20261206_115800_R.MP4 / SOS_REC_20261206_115800_F_x.MP4
_NAME_RE = re.compile(
    r"^(?P<prefix>[A-Z]+(?:_REC)?)_(?P<date>\d{8})_(?P<time>\d{6})_(?P<ch>[A-Z])"
    r"(?:_[^.]*)?\.(?P<ext>[A-Za-z0-9]+)$"
)

_CHUNK = 256 * 1024
_REPLY_TIMEOUT = 20      # seconds to wait for a command reply
_DATA_TIMEOUT = 60       # seconds without a single data byte = stalled


class _RestartNeeded(Exception):
    """A resume offset the camera can't continue from: start the file again."""


class ThinkwareError(Exception):
    """Any failure talking to the camera."""


@dataclass(frozen=True)
class CamFile:
    """One recording on the camera's SD card."""

    folder: str          # e.g. "evt_rec"
    name: str            # e.g. "EVT_20261206_115250_R.MP4"
    prefix: str          # e.g. "EVT"
    channel: str         # "F", "R" or "I"
    recorded: datetime   # naive camera-local time parsed from the filename

    @property
    def cam_path(self) -> str:
        """Absolute path on the camera, as GET_FILE expects it."""
        return f"{_SD_ROOT}/{self.folder}/{self.name}"


def parse_list(text: str) -> list[CamFile]:
    """Parse the cam's list.txt (one Windows-style path per line)."""
    files: list[CamFile] = []
    for raw in text.splitlines():
        line = raw.strip().replace("\\", "/")
        if not line:
            continue
        parts = line.split("/")
        if len(parts) < 2:
            continue
        folder, name = parts[-2], parts[-1]
        m = _NAME_RE.match(name)
        if not m:
            _LOGGER.debug("Skipping unrecognised list entry %r", raw)
            continue
        try:
            recorded = datetime.strptime(m["date"] + m["time"], "%Y%m%d%H%M%S")
        except ValueError:
            continue
        files.append(CamFile(folder, name, m["prefix"], m["ch"], recorded))
    return files


class ThinkwareClient:
    """One session with the camera. Use as ``async with ThinkwareClient(...)``."""

    def __init__(self, host: str) -> None:
        self.host = host
        self.model: str | None = None
        self.uuid: str | None = None
        self._token = 0
        self._cmd_r: asyncio.StreamReader | None = None
        self._cmd_w: asyncio.StreamWriter | None = None
        self._data_r: asyncio.StreamReader | None = None
        self._data_w: asyncio.StreamWriter | None = None
        self._buf = ""                       # undecoded text from the command socket
        self._decoder = json.JSONDecoder()
        self._lock = asyncio.Lock()          # one command in flight at a time

    # --- session -------------------------------------------------------------
    async def __aenter__(self) -> ThinkwareClient:
        await self.connect()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def connect(self) -> None:
        """Open a session: start, read device info, attach the data socket."""
        try:
            self._cmd_r, self._cmd_w = await asyncio.wait_for(
                asyncio.open_connection(self.host, CMD_PORT), 5
            )
        except (OSError, asyncio.TimeoutError) as err:
            raise ThinkwareError(f"Cannot reach {self.host}:{CMD_PORT}: {err}") from err

        reply = await self._command({"token": 0, "msg_id": MSG_START_SESSION})
        self._token = reply.get("param", 0)

        info = await self._command({"msg_id": MSG_DEVICE_INFO})
        # param is a list of single-key dicts: [{"model": ..}, {"uuid": ..}]
        merged: dict = {}
        for item in info.get("param") or []:
            if isinstance(item, dict):
                merged.update(item)
        self.model = merged.get("model")
        self.uuid = merged.get("uuid")

        # The cam streams file bytes to the IP we announce; use the local
        # address of this very connection so it works on any network.
        local_ip = self._cmd_w.get_extra_info("sockname")[0]
        await self._command(
            {"msg_id": MSG_SET_CLIENT_INFO, "param": local_ip, "type": "TCP"}
        )
        try:
            self._data_r, self._data_w = await asyncio.wait_for(
                asyncio.open_connection(self.host, DATA_PORT), 10
            )
        except (OSError, asyncio.TimeoutError) as err:
            await self.close()
            raise ThinkwareError(f"Cannot open data port {DATA_PORT}: {err}") from err

    async def close(self) -> None:
        """Politely end the session and close both sockets."""
        if self._cmd_w and not self._cmd_w.is_closing():
            try:
                await asyncio.wait_for(
                    self._command({"msg_id": MSG_STOP_SESSION}), 5
                )
            except Exception:  # noqa: BLE001 - best effort on shutdown
                pass
        for writer in (self._data_w, self._cmd_w):
            if writer:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:  # noqa: BLE001
                    pass
        self._cmd_w = self._data_w = None

    # --- commands ------------------------------------------------------------
    @staticmethod
    def _check_allowed(msg: dict) -> None:
        """Refuse anything that could change or delete data on the camera."""
        msg_id = msg.get("msg_id")
        if msg_id not in _ALLOWED_MSG_IDS:
            raise ThinkwareError(f"Refusing to send non-allow-listed msg_id {msg_id}")
        if msg_id == MSG_GET_STATUS:
            param = str(msg.get("param", ""))
            if not param.startswith(_ALLOWED_STATUS_PREFIXES):
                raise ThinkwareError(f"Refusing GET_STATUS param {param!r}")
        if msg_id == MSG_PUT_FILE and msg.get("param") not in _ALLOWED_PUT_PATHS:
            raise ThinkwareError(f"Refusing PUT_FILE to {msg.get('param')!r}")
        if msg_id == MSG_SET_STATUS and msg.get("param") not in _ALLOWED_SET_STATUS:
            raise ThinkwareError(f"Refusing SET_STATUS {msg.get('param')!r}")

    async def _read_message(self, timeout: float) -> dict:
        """Return the next complete JSON object from the command socket."""
        assert self._cmd_r is not None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            self._buf = self._buf.lstrip()
            if self._buf:
                try:
                    obj, end = self._decoder.raw_decode(self._buf)
                    self._buf = self._buf[end:]
                    return obj
                except ValueError:
                    pass  # incomplete object; read more
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise ThinkwareError("Timed out waiting for camera reply")
            try:
                chunk = await asyncio.wait_for(self._cmd_r.read(65536), remaining)
            except asyncio.TimeoutError as err:
                raise ThinkwareError("Timed out waiting for camera reply") from err
            if not chunk:
                raise ThinkwareError("Camera closed the connection")
            self._buf += chunk.decode("utf-8", "replace")

    async def _wait_for(self, msg_id: int, timeout: float = _REPLY_TIMEOUT) -> dict:
        """Read messages until one with ``msg_id`` arrives (others are logged)."""
        while True:
            msg = await self._read_message(timeout)
            if msg.get("msg_id") == msg_id:
                return msg
            _LOGGER.debug("Ignoring camera message %s", msg)

    async def _command(self, msg: dict, timeout: float = _REPLY_TIMEOUT) -> dict:
        """Send one allow-listed command and return its reply."""
        self._check_allowed(msg)
        if self._cmd_w is None:
            raise ThinkwareError("Not connected")
        msg = {"token": self._token, **msg} if "token" not in msg else msg
        async with self._lock:
            self._cmd_w.write(json.dumps(msg).encode())
            await self._cmd_w.drain()
            reply = await self._wait_for(msg["msg_id"], timeout)
        if reply.get("rval", 0) < 0:
            raise ThinkwareError(f"Camera rejected {msg['msg_id']}: {reply}")
        return reply

    # --- file listing --------------------------------------------------------
    async def list_files(self, list_types: set[int]) -> list[CamFile]:
        """List recordings for the given category type ids (deduplicated)."""
        seen: dict[str, CamFile] = {}
        for list_type in sorted(list_types):
            # flags = (type << 8) | 33 ; the "all" flag (3873) only returns
            # parking-motion files on the U1000 Plus, so ask per category.
            flags = (list_type << 8) | 33
            await self._command(
                {"msg_id": MSG_GET_STATUS, "param": f"filelist;{flags}"}, 30
            )
            data = await self._fetch_to_memory(_LIST_FILE)
            for cam_file in parse_list(data.decode("utf-8", "replace")):
                seen.setdefault(cam_file.cam_path, cam_file)
        return list(seen.values())

    async def _fetch_to_memory(self, cam_path: str) -> bytes:
        """Download a small file (the list) into memory."""
        chunks: list[bytes] = []

        async def sink(chunk: bytes) -> None:
            chunks.append(chunk)

        local, cam_md5 = await self._get_file(cam_path, sink)
        if cam_md5 and cam_md5 != local:
            raise ThinkwareError(f"md5 mismatch for {cam_path}")
        return b"".join(chunks)

    # --- settings ------------------------------------------------------------
    async def read_settings(self) -> bytes:
        """The camera's setup.cfg (a few hundred bytes)."""
        return await self._fetch_to_memory(CFG_READ_PATH)

    async def write_settings(self, data: bytes) -> None:
        """Upload a new setup.cfg and apply it, exactly as the app does.

        PUT_FILE to the scratch path with size + md5, send the bytes on the
        data socket, wait for "put_file_complete", then SET_STATUS "cfg_set;".
        The caller builds ``data`` with settings.apply(), which refuses any
        change outside the exposed fields.
        """
        assert self._data_w is not None
        digest = hashlib.md5(data).hexdigest()  # noqa: S324 - the camera's own check
        await self._command(
            {"msg_id": MSG_PUT_FILE, "param": CFG_WRITE_PATH, "offset": 0,
             "size": len(data), "md5sum": digest}
        )  # fmt: skip
        self._data_w.write(data)
        await self._data_w.drain()
        done = await self._wait_for(MSG_NOTIFICATION, 30)
        if done.get("type") != "put_file_complete":
            raise ThinkwareError(f"Settings upload failed: {done}")
        await self._command({"msg_id": MSG_SET_STATUS, "param": "cfg_set;"}, 30)

    # --- downloads -----------------------------------------------------------
    async def _get_file(
        self,
        cam_path: str,
        sink: Callable[[bytes], "asyncio.Future | None"],
        progress: Callable[[int, int], None] | None = None,
        offset: int = 0,
        on_restart: Callable[[], "asyncio.Future"] | None = None,
    ) -> tuple[str, str | None]:
        """Stream ``cam_path`` (from ``offset``) into ``sink``.

        Returns (md5 of the bytes received, md5 the camera reported or None).
        The caller decides whether they match: after a resume the camera's
        md5 may cover the whole file rather than just this part.

        On a resume the camera still reports the *whole* file size and sends
        the bytes from ``offset`` on (seen on the U1000 Plus). If it sends
        the file from the start instead (data begins with the MP4 header),
        ``on_restart`` is awaited and the whole file is received.
        """
        assert self._data_r is not None
        reply = await self._command(
            {"msg_id": MSG_GET_FILE, "param": cam_path, "offset": offset, "fetch_size": 0}
        )
        size = int(reply.get("size", 0))  # whole file size
        if offset and offset >= size:
            # Our partial file is as long as (or longer than) the real one.
            await self._cancel(cam_path)
            raise _RestartNeeded
        expected = size - offset          # bytes still to come
        md5 = hashlib.md5()  # noqa: S324 - integrity check only, cam uses md5
        received = 0
        first = True
        try:
            while received < expected:
                try:
                    chunk = await asyncio.wait_for(
                        self._data_r.read(min(_CHUNK, expected - received)), _DATA_TIMEOUT
                    )
                except asyncio.TimeoutError as err:
                    raise ThinkwareError(
                        f"Download stalled at {offset + received}/{size}"
                    ) from err
                if not chunk:
                    raise ThinkwareError(f"Data socket closed at {offset + received}/{size}")
                if first:
                    first = False
                    if offset and chunk[4:8] == b"ftyp":
                        # Camera ignored the offset: it is sending everything.
                        _LOGGER.debug("Camera ignored resume offset for %s", cam_path)
                        if on_restart:
                            await on_restart()
                        offset, expected = 0, size
                md5.update(chunk)
                received += len(chunk)
                await sink(chunk)
                if progress:
                    progress(offset + received, size)
        except BaseException:
            # Tell the cam to stop streaming so the session stays usable.
            await self._cancel(cam_path)
            raise

        # The cam reports its own md5 once the transfer completes.
        done = await self._wait_for(MSG_NOTIFICATION, 30)
        cam_md5 = None
        for item in done.get("param") or []:
            if isinstance(item, dict) and "md5sum" in item:
                cam_md5 = item["md5sum"]
        return md5.hexdigest(), (cam_md5.lower() if cam_md5 else None)

    async def _cancel(self, cam_path: str) -> None:
        """Ask the camera to stop streaming a file (best effort)."""
        try:
            await asyncio.wait_for(
                self._command({"msg_id": MSG_CANCEL_GET_FILE, "param": cam_path}), 5
            )
        except Exception:  # noqa: BLE001
            pass

    async def download(
        self,
        cam_file: CamFile,
        dest: str,
        executor: Callable,
        progress: Callable[[int, int], None] | None = None,
    ) -> int:
        """Download ``cam_file`` to ``dest`` atomically; return bytes written.

        ``executor`` runs blocking file I/O off the event loop (HA's
        ``hass.async_add_executor_job``). The file is written as ``dest.part``
        and only renamed into place once the md5 has been verified.

        Resume: the car often drives off mid-download. The ``.part`` file is
        kept, and next time the download asks the camera to start at its
        size. If the camera ignores the offset (the data starts with the MP4
        header again) the part is restarted from scratch instead.
        """
        part = dest + ".part"
        await executor(os.makedirs, os.path.dirname(dest), 0o755, True)
        offset = await executor(_size_or_zero, part)
        try:
            local, cam_md5, offset = await self._fetch_part(cam_file, part, offset, executor, progress)
        except _RestartNeeded:
            # Partial file can't be continued: throw it away, fetch it all.
            await executor(_remove_quietly, part)
            local, cam_md5, offset = await self._fetch_part(cam_file, part, 0, executor, progress)

        ok = cam_md5 is None or cam_md5 == local
        if not ok and offset:
            # After a resume the camera's md5 may be of the whole file.
            ok = cam_md5 == await executor(_md5_file, part)
        if not ok:
            await executor(_remove_quietly, part)  # corrupt: start over next time
            raise ThinkwareError(f"md5 mismatch for {cam_file.name}")
        await executor(os.replace, part, dest)
        return await executor(os.path.getsize, dest)

    async def _fetch_part(
        self, cam_file: CamFile, part: str, offset: int, executor: Callable, progress
    ) -> tuple[str, str | None, int]:
        """Append the camera's bytes from ``offset`` to ``part``.

        Returns (md5 of bytes received, camera md5, offset actually used).
        """
        handle = await executor(open, part, "ab" if offset else "wb")
        used = {"offset": offset}

        async def sink(chunk: bytes) -> None:
            await executor(handle.write, chunk)

        async def restart() -> None:
            # Camera sent the file from the start: drop what we had.
            await executor(handle.seek, 0)
            await executor(handle.truncate, 0)
            used["offset"] = 0

        try:
            local, cam_md5 = await self._get_file(
                cam_file.cam_path, sink, progress, offset, restart
            )
        finally:
            # On error the part is kept: the next sync resumes from here.
            await executor(handle.close)
        return local, cam_md5, used["offset"]


def _size_or_zero(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _md5_file(path: str) -> str:
    digest = hashlib.md5()  # noqa: S324 - integrity check only, cam uses md5
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


async def probe(host: str, timeout: float = 3) -> bool:
    """Cheap reachability check: can we open the command port?"""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, CMD_PORT), timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    try:
        await writer.wait_closed()
    except Exception:  # noqa: BLE001
        pass
    return True
