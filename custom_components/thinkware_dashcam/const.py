"""Constants for the Thinkware Dash Cam integration."""

from __future__ import annotations

DOMAIN = "thinkware_dashcam"

# --- Config entry keys -------------------------------------------------------
CONF_HOST = "host"
CONF_MEDIA_DIR = "media_dir"          # absolute folder clips are written to
CONF_CATEGORIES = "categories"        # list of category keys to sync
CONF_CHANNELS = "channels"            # list of channel letters to sync (F/R/I)
CONF_SCAN_INTERVAL = "scan_interval"  # seconds between "is the cam home?" checks
CONF_NAME = "name"                    # car name, e.g. "Audi" (entry title)
CONF_FOLDER = "folder"                # this car's subfolder of media_dir

DEFAULT_NAME = "Car"

DEFAULT_MEDIA_DIR = "/media/dashcam"
DEFAULT_SCAN_INTERVAL = 120

# --- Camera protocol (Ambarella-style JSON over TCP) -------------------------
CMD_PORT = 7878    # JSON command socket
DATA_PORT = 8787   # raw file bytes arrive here after a GET_FILE (1285)

# --- Clip categories ---------------------------------------------------------
# key -> (camera list type id, filename prefixes, folder name on the NAS,
#         sync priority: lower is downloaded first)
# The cam answers GET_STATUS "filelist;<(type << 8) | 33>" for each type.
# Types 1 and 2 return the same evt_rec listing; prefixes decide the category.
CATEGORIES: dict[str, dict] = {
    "event":      {"type": 1, "prefixes": ("EVT",), "folder": "Event", "priority": 0},
    "sos":        {"type": 5, "prefixes": ("SOS", "SOS_REC"), "folder": "SOS", "priority": 0},
    "manual":     {"type": 2, "prefixes": ("MAN",), "folder": "Manual", "priority": 1},
    "parking":    {"type": 3, "prefixes": ("PAK",), "folder": "Parking Event", "priority": 2},
    "motion":     {"type": 4, "prefixes": ("MOT", "TIM"), "folder": "Parking Motion", "priority": 3},
    "continuous": {"type": 0, "prefixes": ("REC",), "folder": "Continuous", "priority": 4},
}
DEFAULT_CATEGORIES = list(CATEGORIES)

# Channel letter at the end of each filename.
CHANNELS = {"F": "Front", "R": "Rear", "I": "Interior"}
DEFAULT_CHANNELS = ["F", "R"]

# Fired on the HA event bus after each verified download (for automations).
EVENT_FILE_DOWNLOADED = f"{DOMAIN}_file_downloaded"

# Dispatcher signal (per entry) that drives the "new clip" event entity.
SIGNAL_NEW_CLIP = f"{DOMAIN}_new_clip_{{}}"

# --- Dash Cam panel (sidebar catalogue) --------------------------------------
PANEL_URL = "dashcam"                         # /dashcam in the frontend
PANEL_COMPONENT = "thinkware-dashcam-panel"   # custom element name
PANEL_TITLE = "Dash Cam"
PANEL_ICON = "mdi:camcorder"
STATIC_URL = f"/{DOMAIN}_static"              # serves frontend/*.js


def folder_for(name: str) -> str:
    """Car name -> safe folder name ("Jason's car" stays, "a/b" -> "a-b")."""
    cleaned = "".join("-" if c in '/\\:*?"<>|' else c for c in name).strip(" .")
    return cleaned or DEFAULT_NAME


def car_dir(media_dir: str, folder: str | None) -> str:
    """Where one car's clips live: <media_dir>/<folder>.

    Entries made before v0.5 have no folder and use media_dir itself.
    """
    import os  # noqa: PLC0415

    return os.path.join(media_dir, folder) if folder else media_dir
