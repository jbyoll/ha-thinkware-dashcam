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

TELEMETRY_VERSION = 2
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


def _gravity(g: list[list[float]]) -> list[float]:
    """Gravity (and mounting tilt) as seen by the camera: per-axis median.

    The camera is fixed to the windscreen, so over a clip most readings are
    gravity plus small changes; the median ignores braking, turns and knocks.
    """
    return [sorted(v[k] for v in g)[len(g) // 2] for k in range(3)]


def _smooth(g: list[list[float]], half: int) -> list[list[float]]:
    """Centred moving average of the 3-axis readings."""
    out = []
    for i in range(len(g)):
        w = g[max(0, i - half) : i + half + 1]
        out.append([sum(v[k] for v in w) / len(w) for k in range(3)])
    return out


def dynamic_g(g: list[list[float]], dt: float) -> list[float]:
    """The car's own acceleration in g (braking, accelerating, cornering).

    Readings are averaged over ~1 s, so a sharp knock (a door shutting,
    a pothole) doesn't count as G-force; see ``jolts`` for those. Gravity is
    removed using the clip's median reading.
    """
    if not g:
        return []
    grav = _gravity(g)
    return [round(math.dist(v, grav), 3) for v in _smooth(g, max(1, int(0.5 / dt)))]


def jolts(g: list[list[float]], dt: float) -> list[float]:
    """Short sharp knocks in g: the part of each reading the 1 s average misses.

    This is what makes the camera save an Event while parked (door, bump).
    """
    if not g:
        return []
    smooth = _smooth(g, max(1, int(0.5 / dt)))
    return [round(math.dist(v, s), 3) for v, s in zip(g, smooth, strict=True)]


def _peak(values: list[float], dt: float) -> tuple[float | None, float | None]:
    if not values:
        return None, None
    i = max(range(len(values)), key=values.__getitem__)
    return values[i], round(i * dt, 1)


def _gps_accel(gps: list[list[Any]]) -> tuple[float | None, float | None]:
    """Hardest braking and acceleration in g from GPS speed changes.

    Independent of how the camera is mounted, so a good check on the
    G-sensor for straight-line braking.
    """
    rates = [
        (b[3] - a[3]) / 3.6 / (b[0] - a[0]) / 9.81
        for a, b in zip(gps, gps[1:], strict=False)
        if b[0] > a[0]
    ]
    if not rates:
        return None, None
    return round(max(0.0, -min(rates)), 2), round(max(0.0, max(rates)), 2)


ROUTE_STEP_S = 10  # seconds between route points kept for the map search


def route(gps: list[list[Any]]) -> list[list[float]]:
    """Short outline of a clip's GPS track for the panel's map search.

    One point every ROUTE_STEP_S seconds plus the last one, rounded to ~1 m,
    repeated points dropped (a parked car would otherwise give 6 identical).
    """
    pts: list[list[float]] = []
    last_t: float | None = None
    for i, p in enumerate(gps):
        if last_t is not None and p[0] - last_t < ROUTE_STEP_S and i < len(gps) - 1:
            continue
        pt = [round(p[1], 5), round(p[2], 5)]
        if not pts or pts[-1] != pt:
            pts.append(pt)
        last_t = p[0]
    return pts


def _summary(g, gps, dt, first_utc) -> dict[str, Any]:
    peak_g, peak_t = _peak(dynamic_g(g, dt), dt)
    jolt_g, jolt_t = _peak(jolts(g, dt), dt)
    brake_g, accel_g = _gps_accel(gps)
    dist = sum(_haversine(tuple(a[1:3]), tuple(b[1:3])) for a, b in zip(gps, gps[1:], strict=False))
    return {
        "v": TELEMETRY_VERSION,
        "has_gps": bool(gps),
        "max_kmh": max((p[3] for p in gps), default=None),
        "distance_m": round(dist),
        "peak_g": peak_g,      # car's acceleration (smoothed)
        "peak_t": peak_t,
        "jolt_g": jolt_g,      # sharpest knock
        "jolt_t": jolt_t,
        "brake_g": brake_g,    # hardest braking from GPS speed
        "accel_g": accel_g,    # hardest acceleration from GPS speed
        "start": gps[0][1:3] if gps else None,
        "end": gps[-1][1:3] if gps else None,
        "utc_start": first_utc.isoformat() if first_utc else None,
        "route": route(gps),  # for the map search (sent separately, see panel.py)
    }
