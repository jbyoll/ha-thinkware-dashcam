![Thinkware Dash Cam Sync](images/banner.png)

# Thinkware Dash Cam Sync for Home Assistant

> **Unofficial.** A community project, not affiliated with or endorsed by
> Thinkware. "Thinkware" is a trademark of its owner and is used here only to say
> which cameras this works with.

Automatically downloads new recordings from a Thinkware dash cam whenever the car
is home and the camera is on your Wi-Fi, saves them to a folder (e.g. a NAS share)
and makes them browsable in Home Assistant's **Media** panel and on its own
**Dash Cam** page. Everything stays on your network: no Thinkware cloud or account.

Tested with a **U1000 Plus** (firmware 1.00.02) on Home Assistant 2026.12, which
is also the minimum version. Other models that use the THINKWARE DASH CAM LINK
app (U3000, Q1000, Q200, F70 Pro, ...) use the same app protocol and may work, but
are untested; camera settings are only enabled for the U1000 Plus.

## How it works

The camera joins your home Wi-Fi as a client (the "hotspot" connection set up in
the Thinkware app). While it is reachable it exposes the same local protocol the
phone app uses:

| Port | Purpose |
|------|---------|
| TCP 7878 | JSON commands (start session, list files, get file) |
| TCP 8787 | raw file data |

Every *scan interval* the integration checks whether port 7878 answers. When it
does, it lists the recordings on the SD card, works out which are not yet in the
destination folder and downloads them, **most important first** (Event/SOS,
Manual, Parking event, Parking motion, then Continuous) and **newest first** within
each type. Every file is written as `*.part`, checked against the camera's own
md5, then renamed into place, so a car driving off mid-download never leaves a
broken clip. The partial file is kept and the download resumes where it stopped
the next time the car is home.

The client only ever sends a small **allow-list** of commands. Delete, format,
reset, record, Wi-Fi and firmware commands are refused in code; the only write
allowed is the settings file (see *Camera settings*).

Files are saved as:

```
<folder>/<Car name>/<Type>/<YYYY-MM-DD>/<original filename>
/media/dashcam/Audi/Event/2026-12-06/EVT_20261206_115250_F.MP4
```

### Several cars

Add the integration once per camera, each with its own car name and IP. Every
car gets its own folder, sensors and sync, and the Dash Cam page gets a car
filter.

## Install (HACS)

1. In HACS, search for **Thinkware Dash Cam Sync** and download it.
2. Restart Home Assistant.

<details>
<summary>Installing from the repository instead</summary>

HACS > Integrations > ⋮ > Custom repositories > add
`https://github.com/jbyoll/ha-thinkware-dashcam` (type: Integration), then
download **Thinkware Dash Cam Sync** and restart Home Assistant.

</details>

## Set up

1. In the Thinkware app, connect the camera to your home Wi-Fi.
2. Give the camera a **fixed IP** (DHCP reservation) in your router.
   It must be reachable from Home Assistant on TCP 7878 and 8787.
3. Create the destination folder. For a NAS: *Settings > System > Storage >
   Add network storage*, usage **Media**, name e.g. `dashcam`. It appears as
   `/media/dashcam` and in the Media browser under *My media*.
4. *Settings > Devices & services > Add integration > Thinkware Dash Cam Sync*.
   Enter a car name, the IP and the folder, and pick the types and cameras to
   sync. If the car is away, choose to add it anyway: it syncs when it is next home.

### How long clips are kept

Clips are deleted from the destination folder once they are older than the
retention period, counted from when they were recorded. Change it any time
under *Configure* on the integration.

| Setting | Default | Applies to |
|---|---|---|
| Delete clips older than (days) | 90 (about 3 months) | Continuous, Parking event, Parking motion |
| Delete Event, SOS and Manual clips older than (days) | 0 = keep forever | Event, SOS, Manual |

Set either to `0` to keep those clips forever. If you set the integration up
before v0.8.0, nothing is deleted until you open *Configure* and save once. The clean-up runs at start-up,
after each sync and every 6 hours, and removes each clip's thumbnail and
telemetry too. Clips on the camera that are already older than the retention
period are not downloaded.

### Copy clips to OneDrive (optional)

No NAS, or want an off-site copy? Clips can also be copied to OneDrive using
Home Assistant's own [OneDrive integration](https://www.home-assistant.io/integrations/onedrive/).

1. *Settings > Devices & services > Add integration > OneDrive* and sign in.
2. On this integration, *Configure*: pick the OneDrive account under
   **Also copy clips to OneDrive**, and choose the clip types to copy
   (Event, SOS and Manual by default).

Clips are always saved to the local folder first, so the Dash Cam page keeps
working. Without a NAS, point the folder at HA's own disk (e.g. `/media/dashcam`)
and let the retention setting stop it filling up. Each clip is uploaded once, newest and
most important first, to `Apps/Home Assistant/Dash Cam/<car>/<type>/<date>/` in
your OneDrive. Clips already in the folder when you turn it on are uploaded too.
A failed upload is tried again twice, 30 seconds apart; if OneDrive still
can't be reached the upload waits and retries every 15 minutes.
The **OneDrive uploads pending** sensor shows the queue.

Limits: HA's OneDrive integration takes files up to 250 MB, and larger clips
are skipped (with a warning in the log). Continuous footage is several GB a
day, so copying it uses a lot of upload bandwidth and OneDrive space. Clips
deleted locally by retention are **not** deleted from OneDrive.

## Dash Cam panel

A **Dash Cam** page is added to the sidebar: a catalogue of every downloaded
clip, grouped by day with thumbnails. Filter by type (Event, Parking...),
camera (Front/Rear) and period; click a clip to play it, switch between the
Front and Rear views, step through clips with the arrow keys, or download it.

**Finding a clip.**

* **By date and time:** choose **Pick dates…** in the period list, then set a
  day range and, if you like, a time of day (for example 17:00 to 18:30 on any
  day in that range; a window like 22:00 to 02:00 runs over midnight).
* **By place:** switch from **List** to **Map**. Every matching clip's route is
  drawn on the map, coloured by type. Move or zoom the map and the list below
  shows only the clips that pass through that area. Tap a route to play it.
  Both searches work together: pick a day, then zoom in on where you were.
  Clips without a GPS fix (the camera had none yet) don't appear on the map.

**GPS and G-force.** Thinkware clips carry the camera's GPS (once a second) and
G-sensor (10 times a second). The player shows the route on a map with a dot
that follows the video, plus a speed and G-force graph. Click the graph to jump.

* **G-force** is the car's own acceleration (braking, accelerating, cornering),
  averaged over a second so road vibration doesn't count.
* **Knocks** are short sharp jolts such as a door shutting or a pothole, shown as
  separate bars. These are usually what makes the camera save an Event clip.
* **Braking** is worked out from the GPS speed, as an independent check.

Cards show top speed, G-force and knocks when they are notable. The map is Home
Assistant's own map (same tiles and theme as the Map card); the moving dot uses
an internal part of that map, so if a future Home Assistant release changes it
you still get the route, just without the dot.

Thumbnails are made with ffmpeg (built into Home Assistant) and kept in a
hidden `.thumbs` folder next to the clips.

> Clips are H.265/HEVC. Safari plays them, and Chrome / Edge do when the
> computer has hardware HEVC decoding (most recent PCs and Macs). If a clip won't
> play, use **Download** and open it in VLC.

## Camera settings

Common settings appear on the device page under *Configuration*, as switches and
drop-downs: voice recording, speed stamp, parking mode and sensitivities,
battery protection and cut-off voltage, HDR / Super Night Vision, safety camera
and ADAS alerts, volumes and LEDs. They show the values last read from the camera.

A change is saved to the camera the next time it is reachable (straight away if
the car is home), exactly the way the Thinkware app does it, and then read back
to confirm. Until then the entity shows the new value with `pending: true`.

For safety only these settings are exposed. Resolution (needs a card format),
memory partition, formatting, ADAS reset, Wi-Fi and internet settings are left
to the Thinkware app, and every write is checked so that nothing else in the
settings file changes. Supported model: U1000 Plus.

## Entities

| Entity | Meaning |
|--------|---------|
| `binary_sensor.*_online` | Camera reachable (car is home) |
| `sensor.*_sync_status` | offline / idle / syncing / error. Attributes: current file, progress, last error, files on camera |
| `sensor.*_files_pending` | Files left in the current sync |
| `sensor.*_sync_progress` | % of the current sync (attributes: files done / total) |
| `sensor.*_sync_finishes` | Estimated finish time of the current sync |
| `sensor.*_download_speed` | Average download speed of the current sync (MB/s) |
| `device_tracker.*_last_position` | Where the car was in its newest clip with a GPS fix (not live) |
| `sensor.*_last_download` | Time of the last completed download (attribute `path`) |
| `button.*_sync_now` | Check and sync immediately |
| `event.*_new_clip` | Fires for every downloaded file (event type = clip type), so downloads show in the logbook and can trigger automations |
| `select.*` / `switch.*` (Configuration) | Camera settings, see *Camera settings* |

Each finished download also fires the `thinkware_dashcam_file_downloaded` event
with `path`, `name`, `category`, `channel`, `recorded`, `size` and
`media_content_id`, for example to send a notification when a new Event clip arrives.

## Notes

* Throughput over Wi-Fi is about 1 MB/s, so syncing every Continuous clip may not
  finish before the car leaves again. The prioritisation keeps the important clips first.
* The camera serves one app session at a time. While the phone app is connected
  the sync can't connect; it retries on the next poll.
* Old clips are never deleted from the camera. It overwrites them itself (loop
  recording). On the NAS, old clips are removed by the retention setting above.
  The integration remembers what it has downloaded, so clips deleted by retention
  or by hand are not downloaded again.

## Licence

MIT
