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
CONF_RETENTION_DAYS = "retention_days"                    # delete clips older than this
CONF_INCIDENT_RETENTION_DAYS = "incident_retention_days"  # same, Event/SOS/Manual
CONF_ONEDRIVE_ENTRY = "onedrive_entry"            # OneDrive config entry to copy to
CONF_ONEDRIVE_CATEGORIES = "onedrive_categories"  # which clip types to copy

DEFAULT_NAME = "Car"

DEFAULT_MEDIA_DIR = "/media/dashcam"
# How often to check the NAS folder is still there (Repairs warning).
MEDIA_CHECK_MINUTES = 10
DEFAULT_SCAN_INTERVAL = 120

# --- Retention ---------------------------------------------------------------
# Clips older than this many days (by recording time) are deleted from the NAS.
# 0 means keep forever. Incident clips (Event, SOS, Manual) have their own
# setting so they can be kept longer than everyday driving and parking footage.
DEFAULT_RETENTION_DAYS = 90
DEFAULT_INCIDENT_RETENTION_DAYS = 0
MAX_RETENTION_DAYS = 3650
INCIDENT_CATEGORIES = ("event", "sos", "manual")
RETENTION_CHECK_HOURS = 6  # how often old clips are looked for

# --- OneDrive copy (optional) ------------------------------------------------
# Uses HA's OneDrive integration; files land in Apps/Home Assistant/<root>/.
ONEDRIVE_ROOT = "Dash Cam"
DEFAULT_ONEDRIVE_CATEGORIES = list(INCIDENT_CATEGORIES)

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
