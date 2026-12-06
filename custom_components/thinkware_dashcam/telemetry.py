"""GPS + G-sensor telemetry embedded in Thinkware (Ambarella) MP4 clips.

Each clip has a timed text track (handler "text", name "Ambarella EXT") with
one sample every 100 ms. A sample is a 2-byte length then ASCII like:

    gsensori,4,2048,053,290,325;GNRMC,213429.000,A,3745.84,S,14518.22,E,21.92,103.00,061226,,,A,V*27

* ``gsensori,<range g>,<full scale>,x,y,z``: accelerometer, counts per g =
  full scale / range (2048 / 4 = 512). Includes gravity.
* ``GNRMC`` / ``GPRMC``: standard NMEA, about once a second (speed in knots).
  ``CAR,0,0,...`` stands in when there is no fix.

Only the MP4 index (moov, at the end of the file) and the small text
samples are read, never the video itself.
"""

from __future__ import annotations

import math
import os
import struct
from datetime import UTC, datetime
from typing import Any

TELEMETRY_VERSION = 1
_KNOTS_TO_KMH = 1.852
_CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl"}


class TelemetryError(Exception):
    """The file has no readable telemetry track."""


# --- MP4 box reading ---------------------------------------------------------
def _boxes(fh, start: int, end: int):
    """Yield (type, payload_start, box_end) for boxes between start and end."""
    pos = start
    while pos + 8 <= end:
        fh.seek(pos)
        head = fh.read(16)
        size, typ = struct.unpack(">I4s", head[:8])
        hdr = 8
        if size == 1:
            size = struct.unpack(">Q", head[8:16])[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr:
            return
        yield typ, pos + hdr, pos + size
        pos += size


def _find(fh, start: int, end: int, path: list[bytes]):
    """First box matching a path like [b"moov", b"mvhd"]."""
    for typ, body, box_end in _boxes(fh, start, end):
        if typ == path[0]:
            if len(path) == 1:
                return body, box_end
            return _find(fh, body, box_end, path[1:])
    return None


def _text_track_samples(fh, file_size: int) -> tuple[list[bytes], float]:
    """Raw samples of the 'text' track and the seconds between samples."""
    moov = _find(fh, 0, file_size, [b"moov"])
    if not moov:
        raise TelemetryError("no moov box")
    for typ, body, end in _boxes(fh, *moov):
        if typ != b"trak":
            continue
        mdia = _find(fh, body, end, [b"mdia"])
        hdlr = mdia and _find(fh, *mdia, [b"hdlr"])
        if not hdlr:
            continue
        fh.seek(hdlr[0] + 8)
        if fh.read(4) != b"text":
            continue
        mdhd = _find(fh, *mdia, [b"mdhd"])
        fh.seek(mdhd[0])
        version = fh.read(1)[0]
        fh.seek(mdhd[0] + (20 if version == 1 else 12))
        timescale = struct.unpack(">I", fh.read(4))[0] or 1000
        stbl = _find(fh, *mdia, [b"minf", b"stbl"])
        return _read_samples(fh, stbl, timescale)
    raise TelemetryError("no text track")


def _read_samples(fh, stbl: tuple[int, int], timescale: int) -> tuple[list[bytes], float]:
    tables = {typ: (body, end) for typ, body, end in _boxes(fh, *stbl)}

    def read(typ: bytes) -> bytes:
        body, end = tables[typ]
        fh.seek(body)
        return fh.read(end - body)

    # Sample sizes
    stsz = read(b"stsz")
    fixed, count = struct.unpack(">II", stsz[4:12])
    sizes = [fixed] * count if fixed else list(struct.unpack(f">{count}I", stsz[12 : 12 + 4 * count]))
    # Chunk offsets (32 or 64 bit)
    if b"stco" in tables:
        raw = read(b"stco")
        n = struct.unpack(">I", raw[4:8])[0]
        chunks = list(struct.unpack(f">{n}I", raw[8 : 8 + 4 * n]))
    else:
        raw = read(b"co64")
        n = struct.unpack(">I", raw[4:8])[0]
        chunks = list(struct.unpack(f">{n}Q", raw[8 : 8 + 8 * n]))
    # Samples per chunk (runs of first_chunk, samples_per_chunk, desc)
    raw = read(b"stsc")
    n = struct.unpack(">I", raw[4:8])[0]
    runs = [struct.unpack(">III", raw[8 + 12 * i : 20 + 12 * i]) for i in range(n)]
    # Time between samples (first stts entry; the camera uses a fixed rate)
    raw = read(b"stts")
    delta = struct.unpack(">II", raw[8:16])[1] if struct.unpack(">I", raw[4:8])[0] else 100

    samples: list[bytes] = []
    index = 0
    for ci, offset in enumerate(chunks):
        per_chunk = 1
        for first, spc, _ in runs:
            if ci + 1 >= first:
                per_chunk = spc
        fh.seek(offset)
        for _ in range(per_chunk):
            if index >= count:
                break
            samples.append(fh.read(sizes[index]))
            index += 1
    return samples, delta / timescale


# --- parsing -------------------------------------------------------------------
def _nmea_deg(value: str, hemi: str) -> float | None:
    """ddmm.mmmm + N/S/E/W -> signed decimal degrees."""
    if not value:
        return None
    raw = float(value)
    degrees = int(raw // 100)
    out = degrees + (raw - degrees * 100) / 60
    return -out if hemi in ("S", "W") else out


def _parse_rmc(fields: list[str]) -> dict[str, Any] | None:
    """GNRMC/GPRMC fields -> fix, or None without a valid fix."""
    if len(fields) < 10 or fields[2] != "A":
        return None
    lat = _nmea_deg(fields[3], fields[4])
    lon = _nmea_deg(fields[5], fields[6])
    if lat is None or lon is None:
        return None
    try:
        kmh = float(fields[7] or 0) * _KNOTS_TO_KMH
        course = float(fields[8]) if fields[8] else None
        hhmmss, ddmmyy = fields[1].split(".")[0], fields[9]
        utc = datetime.strptime(ddmmyy + hhmmss, "%d%m%y%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return None
    return {"lat": lat, "lon": lon, "kmh": kmh, "course": course, "utc": utc}


def _haversine(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Metres between two lat/lon points."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371000 * 2 * math.asin(math.sqrt(h))


def extract(path: str) -> dict[str, Any]:
    """Telemetry of one clip as a JSON-ready dict (see module docstring)."""
    with open(path, "rb") as fh:
        samples, dt = _text_track_samples(fh, os.path.getsize(path))

    g: list[list[float]] = []       # [x, y, z] in g, one per sample (dt apart)
    gps: list[list[Any]] = []       # [t, lat, lon, km/h, course]
    first_utc: datetime | None = None
    for i, sample in enumerate(samples):
        text = sample[2:].decode("ascii", "replace") if len(sample) > 2 else ""
        accel: list[float] | None = None
        for part in text.strip().split(";"):
            fields = part.strip().split("*")[0].split(",")
            tag = fields[0]
            if tag.startswith("gsensor") and len(fields) >= 6:
                try:
                    per_g = int(fields[2]) / int(fields[1])
                    accel = [round(int(v) / per_g, 3) for v in fields[3:6]]
                except (ValueError, ZeroDivisionError):
                    accel = None
            elif tag.endswith("RMC"):
                fix = _parse_rmc(fields)
                if fix:
                    first_utc = first_utc or fix["utc"]
                    gps.append(
                        [round(i * dt, 2), round(fix["lat"], 6), round(fix["lon"], 6),
                         round(fix["kmh"], 1), fix["course"]]
                    )  # fmt: skip
        g.append(accel or (g[-1] if g else [0.0, 0.0, 0.0]))

    return {"v": TELEMETRY_VERSION, "dt": dt, "g": g, "gps": gps, "summary": _summary(g, gps, dt, first_utc)}


def dynamic_g(g: list[list[float]], dt: float) -> list[float]:
    """Acceleration without gravity: distance from a 2 s rolling average."""
    half = max(1, int(1.0 / dt))
    out: list[float] = []
    for i in range(len(g)):
        window = g[max(0, i - half) : i + half + 1]
        base = [sum(v[k] for v in window) / len(window) for k in range(3)]
        out.append(round(math.dist(g[i], base), 3))
    return out


def _summary(g, gps, dt, first_utc) -> dict[str, Any]:
    dyn = dynamic_g(g, dt) if g else []
    peak = max(range(len(dyn)), key=dyn.__getitem__) if dyn else None
    dist = sum(_haversine(tuple(a[1:3]), tuple(b[1:3])) for a, b in zip(gps, gps[1:], strict=False))
    return {
        "has_gps": bool(gps),
        "max_kmh": max((p[3] for p in gps), default=None),
        "distance_m": round(dist),
        "peak_g": dyn[peak] if peak is not None else None,
        "peak_t": round(peak * dt, 1) if peak is not None else None,
        "start": gps[0][1:3] if gps else None,
        "end": gps[-1][1:3] if gps else None,
        "utc_start": first_utc.isoformat() if first_utc else None,
    }
