"""Camera settings: the U1000 Plus setup.cfg layout and safe edits to it.

The camera keeps its settings in a binary file, ``/tmp/SD0/SETTING/setup.cfg``
(655 bytes on the U1000 Plus). The Thinkware app reads it, changes values at
fixed byte offsets, uploads the result to ``/tmp/FL0/__tmp_setup.cfg`` and
sends ``cfg_set;`` to apply it. Offsets, sizes and option values below come
from the app's own settings page (``tw.js``, ``model_u1000plus``).

Only a curated set of settings is exposed. Resolution (needs a card format),
memory partition, format, ADAS reset, Wi-Fi band, internet mode, language and
time settings are deliberately left out.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

CFG_READ_PATH = "/tmp/SD0/SETTING/setup.cfg"
CFG_WRITE_PATH = "/tmp/FL0/__tmp_setup.cfg"

# Header fields used as sanity checks before any write.
_OFF_SIZE = 0x00      # the app calls it "checksum" but it holds the file size
_OFF_PRODUCT = 0x08   # model name, 16 bytes, NUL padded

SUPPORTED_MODELS = {"U1000Plus": 655}


@dataclass(frozen=True)
class Setting:
    """One editable value in setup.cfg."""

    key: str
    offset: int
    size: int                                  # 1 (char) or 4 (int32 LE)
    kind: str                                  # "switch" or "select"
    options: dict[int, str] = field(default_factory=dict)  # select: value -> label
    icon: str | None = None


_SENS5 = {1: "Lowest", 2: "Low", 3: "Mid", 4: "High", 5: "Highest"}
_LMH = {0: "Disabled", 1: "Low", 2: "Mid", 3: "High"}
_VOL = {0: "0", 1: "1", 2: "2", 3: "3"}

SETTINGS: tuple[Setting, ...] = (
    # --- Recording ---------------------------------------------------------
    Setting("audio_record", 0x64, 4, "switch", icon="mdi:microphone"),
    Setting("speed_stamp", 0x200, 4, "switch", icon="mdi:speedometer"),
    Setting("front_brightness", 0x40, 4, "select", {0: "Dark", 1: "Mid", 2: "Bright"}, "mdi:brightness-6"),
    Setting("hdr", 0x249, 1, "select", {0: "Disabled", 1: "Enabled", 2: "Auto"}, "mdi:hdr"),
    # Stored as two flags, driving (0x218) and parking (0x1FC); see
    # _NIGHT_VISION below. Values here are the app's combined choice.
    Setting(
        "super_night_vision", 0x218, 4, "select",
        {0: "Disabled", 1: "Continuous mode", 2: "Parking mode", 3: "Continuous + parking"},
        "mdi:weather-night",
    ),  # fmt: skip
    Setting(
        "event_sensitivity", 0x78, 4, "select",
        {0: "Disabled", 1: "Lowest", 2: "Low", 3: "Mid", 4: "High"}, "mdi:car-brake-alert",
    ),  # fmt: skip
    # --- Parking -----------------------------------------------------------
    Setting(
        "parking_mode", 0xB4, 4, "select",
        {0: "Disabled", 1: "Motion detection", 2: "Time lapse", 4: "Energy saving"}, "mdi:parking",
    ),  # fmt: skip
    Setting("parking_impact_sensitivity", 0xB0, 4, "select", _SENS5, "mdi:car-emergency"),
    Setting("motion_sensitivity", 0xC4, 4, "select", _SENS5, "mdi:motion-sensor"),
    Setting(
        "parking_wait_time", 0x260, 1, "select",
        {1: "30 s", 2: "1 min", 3: "2 min", 4: "3 min", 5: "4 min", 6: "5 min"}, "mdi:timer-sand",
    ),  # fmt: skip
    Setting("smart_parking", 0x25B, 1, "switch", icon="mdi:car-clock"),
    Setting("radar", 0x241, 1, "switch", icon="mdi:radar"),
    Setting("battery_protection", 0x1D0, 4, "switch", icon="mdi:car-battery"),
    Setting(
        "cutoff_voltage_12v", 0xCC, 4, "select",
        {i: f"{11.6 + i / 10:.1f} V" for i in range(9)}, "mdi:flash-triangle",
    ),  # fmt: skip
    Setting(
        "battery_vehicle_type", 0x27C, 1, "select",
        {0: "Regular", 1: "Hybrid", 2: "Electric"}, "mdi:car-electric",
    ),  # fmt: skip
    # --- Safety / ADAS -----------------------------------------------------
    Setting("safety_camera_alert", 0x74, 4, "switch", icon="mdi:cctv"),
    Setting("mobile_zone_alert", 0x224, 4, "switch", icon="mdi:police-badge"),
    Setting("fvdw", 0x1EC, 4, "switch", icon="mdi:car-arrow-right"),
    Setting("fcws", 0x1E8, 4, "select", _LMH, "mdi:car-brake-alert"),
    Setting("low_speed_fcws", 0x210, 4, "select", _LMH, "mdi:car-brake-alert"),
    Setting("ldws", 0x1C4, 4, "select", _LMH, "mdi:road-variant"),
    Setting(
        "ldws_speed", 0x1E0, 4, "select",
        {0: "50 km/h", 1: "60 km/h", 2: "80 km/h", 3: "100 km/h"}, "mdi:speedometer",
    ),  # fmt: skip
    Setting("adas_vehicle_type", 0x1D4, 4, "select", {0: "Sedan", 1: "SUV", 2: "Truck / bus"}, "mdi:car"),
    # --- System ------------------------------------------------------------
    Setting("system_volume", 0x70, 4, "select", _VOL, "mdi:volume-high"),
    Setting("adas_volume", 0x220, 4, "select", _VOL, "mdi:volume-medium"),
    Setting("safety_camera_volume", 0x255, 1, "select", _VOL, "mdi:volume-medium"),
    Setting("security_led", 0xD8, 4, "switch", icon="mdi:led-on"),
    Setting("rear_led", 0x228, 4, "switch", icon="mdi:led-on"),
)
BY_KEY = {s.key: s for s in SETTINGS}


# Super Night Vision: the app shows one choice but the file has two int32
# flags. choice = drive + (2 if parking else 0). Turning driving night vision
# on also turns HDR off, as the app does (they can't run together).
_NV_DRIVE = 0x218
_NV_PARK = 0x1FC
_HDR = 0x249


class SettingsError(Exception):
    """The config file is not one we understand; nothing is written."""


def _check(cfg: bytes) -> str:
    """Validate a setup.cfg we read; return the model name."""
    if len(cfg) < 0x20:
        raise SettingsError("setup.cfg too short")
    model = cfg[_OFF_PRODUCT : _OFF_PRODUCT + 16].split(b"\0")[0].decode("ascii", "replace")
    expected = SUPPORTED_MODELS.get(model)
    if expected is None:
        raise SettingsError(f"camera settings for model {model!r} are not supported")
    if len(cfg) != expected or struct.unpack_from("<I", cfg, _OFF_SIZE)[0] != expected:
        raise SettingsError(f"unexpected setup.cfg size {len(cfg)} for {model}")
    return model


def read_value(cfg: bytes, setting: Setting) -> int:
    if setting.key == "super_night_vision":
        drive = struct.unpack_from("<i", cfg, _NV_DRIVE)[0]
        park = struct.unpack_from("<i", cfg, _NV_PARK)[0]
        return (1 if drive == 1 else 0) + (2 if park == 1 else 0)
    if setting.size == 1:
        return cfg[setting.offset]
    return struct.unpack_from("<i", cfg, setting.offset)[0]


def parse(cfg: bytes) -> dict[str, int]:
    """All exposed settings from a setup.cfg."""
    _check(cfg)
    return {s.key: read_value(cfg, s) for s in SETTINGS}


def apply(cfg: bytes, changes: dict[str, int]) -> bytes:
    """setup.cfg with ``changes`` written in. Refuses anything unexpected."""
    _check(cfg)
    out = bytearray(cfg)
    touched: set[int] = set()
    for key, value in changes.items():
        setting = BY_KEY.get(key)
        if setting is None:
            raise SettingsError(f"unknown setting {key}")
        allowed = {0, 1} if setting.kind == "switch" else set(setting.options)
        if value not in allowed:
            raise SettingsError(f"{value!r} is not a valid value for {key}")
        if key == "super_night_vision":
            drive, park = int(value in (1, 3)), int(value in (2, 3))
            struct.pack_into("<i", out, _NV_DRIVE, drive)
            struct.pack_into("<i", out, _NV_PARK, park)
            touched.update(range(_NV_DRIVE, _NV_DRIVE + 4))
            touched.update(range(_NV_PARK, _NV_PARK + 4))
            if drive:
                out[_HDR] = 0
                touched.add(_HDR)
            continue
        if setting.size == 1:
            out[setting.offset] = value
        else:
            struct.pack_into("<i", out, setting.offset, value)
        touched.update(range(setting.offset, setting.offset + setting.size))
    # Belt and braces: nothing outside the edited fields may differ.
    for i, (a, b) in enumerate(zip(cfg, out, strict=True)):
        if a != b and i not in touched:
            raise SettingsError(f"byte {i:#x} changed unexpectedly")
    return bytes(out)
