"""Backend for the "Dash Cam" sidebar panel.

* WebSocket ``thinkware_dashcam/clips``: catalogue of downloaded clips,
  with signed thumbnail URLs, plus each camera's sync status.
* WebSocket ``thinkware_dashcam/sync``: start a sync now.
* WebSocket ``thinkware_dashcam/routes``: a short GPS outline of every clip,
  for the panel's map search (kept out of ``clips`` so that stays small).
* HTTP ``/api/thinkware_dashcam/thumb/<entry_id>/<file>.jpg``: thumbnails
  (auth required; the panel gets signed URLs so plain <img> tags work).
* The panel itself: a plain web component in ``frontend/``, registered with
  ``panel_custom`` while at least one camera is set up.

Video playback goes through HA's own ``media_source/resolve_media``, called by
the panel, so this file needs no auth code for the clips themselves.
"""

from __future__ import annotations

import os
from datetime import timedelta
from typing import Any

import voluptuous as vol
from aiohttp import web

from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.http import KEY_HASS

from .telemetry import dynamic_g, jolts
from .const import (
    DOMAIN,
    PANEL_COMPONENT,
    PANEL_ICON,
    PANEL_TITLE,
    PANEL_URL,
    STATIC_URL,
)

THUMB_URL = f"/api/{DOMAIN}/thumb/{{entry_id}}/{{name}}"
_THUMB_SIGN_TTL = timedelta(hours=12)
_DATA_SETUP = f"{DOMAIN}_panel_setup"  # hass.data flag: static path + API done
_DATA_PANEL = f"{DOMAIN}_panel_registered"


def _version(hass: HomeAssistant) -> str:
    """Integration version, used to bust the browser cache of the panel JS."""
    from homeassistant.loader import async_get_loaded_integration  # noqa: PLC0415

    return str(async_get_loaded_integration(hass, DOMAIN).version or "0")


async def async_setup_api(hass: HomeAssistant) -> None:
    """Register static files, the thumbnail view and WS commands (once)."""
    if hass.data.get(_DATA_SETUP):
        return
    hass.data[_DATA_SETUP] = True
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(
                STATIC_URL,
                os.path.join(os.path.dirname(__file__), "frontend"),
                cache_headers=False,  # versioned by ?v= instead
            )
        ]
    )
    hass.http.register_view(ThumbView())
    websocket_api.async_register_command(hass, ws_clips)
    websocket_api.async_register_command(hass, ws_sync)
    websocket_api.async_register_command(hass, ws_telemetry)
    websocket_api.async_register_command(hass, ws_routes)


async def async_register_panel(hass: HomeAssistant) -> None:
    """Show "Dash Cam" in the sidebar (no-op if already there)."""
    if hass.data.get(_DATA_PANEL):
        return
    hass.data[_DATA_PANEL] = True
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_URL,
        webcomponent_name=PANEL_COMPONENT,
        sidebar_title=PANEL_TITLE,
        sidebar_icon=PANEL_ICON,
        module_url=f"{STATIC_URL}/{PANEL_COMPONENT}.js?v={_version(hass)}",
        require_admin=False,
    )


@callback
def async_remove_panel(hass: HomeAssistant) -> None:
    """Take the panel out of the sidebar (last camera removed)."""
    if hass.data.pop(_DATA_PANEL, False):
        frontend.async_remove_panel(hass, PANEL_URL)


def _loaded_entries(hass: HomeAssistant) -> list[Any]:
    """Config entries whose coordinator is running."""
    return [
        e
        for e in hass.config_entries.async_loaded_entries(DOMAIN)
        if getattr(e, "runtime_data", None) is not None
    ]


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/clips", vol.Optional("force", default=False): bool}
)
@websocket_api.async_response
async def ws_clips(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Every camera's status and its clips, newest first."""
    cameras: list[dict[str, Any]] = []
    clips: list[dict[str, Any]] = []
    for entry in _loaded_entries(hass):
        coord = entry.runtime_data
        st = coord.state
        cameras.append(
            {
                "entry_id": entry.entry_id,
                "title": entry.title,  # the car name
                "status": st.status,
                "online": st.online,
                "pending": st.pending,
                "current_file": st.current_file,
                "current_progress": st.current_progress,
                "run_total": st.run_total,
                "run_done": st.run_done,
                "progress": st.progress,
                "speed": st.speed,
                "eta": st.eta.isoformat() if st.eta else None,
                "last_sync_finished": (
                    st.last_sync_finished.isoformat() if st.last_sync_finished else None
                ),
                "last_error": st.last_error,
                "media_dir": coord.media_dir,
            }
        )
        for clip in await coord.library.async_clips(force=msg["force"]):
            channels = {}
            for ch, info in clip["channels"].items():
                thumb = None
                if info["has_thumb"]:
                    thumb = async_sign_path(
                        hass,
                        THUMB_URL.format(
                            entry_id=entry.entry_id,
                            name=os.path.splitext(info["name"])[0] + ".jpg",
                        ),
                        _THUMB_SIGN_TTL,
                        refresh_token_id=connection.refresh_token_id,
                    )
                channels[ch] = {**info, "thumb": thumb}
            item = {**clip, "entry_id": entry.entry_id, "channels": channels}
            if tel := clip.get("telemetry"):
                # The route goes out through thinkware_dashcam/routes instead.
                item["telemetry"] = {k: v for k, v in tel.items() if k != "route"}
            clips.append(item)
    clips.sort(key=lambda c: c["recorded"], reverse=True)
    connection.send_result(
        msg["id"], {"cameras": cameras, "clips": clips, "version": _version(hass)}
    )


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/routes"})
@websocket_api.async_response
async def ws_routes(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """GPS outline of every clip that has one, for the panel's map search."""
    routes: list[dict[str, Any]] = []
    for entry in _loaded_entries(hass):
        for clip in await entry.runtime_data.library.async_clips():
            if path := (clip.get("telemetry") or {}).get("route"):
                routes.append({"entry_id": entry.entry_id, "id": clip["id"], "route": path})
    connection.send_result(msg["id"], {"routes": routes})


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/sync", vol.Required("entry_id"): str}
)
@websocket_api.async_response
async def ws_sync(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Check for the camera now and sync if it is home (same as the button)."""
    for entry in _loaded_entries(hass):
        if entry.entry_id == msg["entry_id"]:
            await entry.runtime_data.async_request_refresh()
            connection.send_result(msg["id"])
            return
    connection.send_error(msg["id"], "not_found", "Camera not found")


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/telemetry",
        vol.Required("entry_id"): str,
        vol.Required("name"): str,
    }
)
@websocket_api.async_response
async def ws_telemetry(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """GPS track, G-sensor samples and impact curve of one clip file."""
    for entry in _loaded_entries(hass):
        if entry.entry_id == msg["entry_id"]:
            data = await entry.runtime_data.library.async_telemetry(msg["name"])
            if data is None:
                break
            # Gravity-free acceleration for the graph, computed on request.
            data = {
                **data,
                "dyn": dynamic_g(data["g"], data["dt"]),
                "jolt": jolts(data["g"], data["dt"]),
            }
            connection.send_result(msg["id"], data)
            return
    connection.send_error(msg["id"], "not_found", "No telemetry for this clip")


class ThumbView(HomeAssistantView):
    """Serves thumbnail JPEGs from <media_dir>/.thumbs/."""

    url = THUMB_URL
    name = f"api:{DOMAIN}:thumb"
    requires_auth = True  # signed URLs from ws_clips satisfy this

    async def get(self, request: web.Request, entry_id: str, name: str) -> web.StreamResponse:
        hass = request.app[KEY_HASS]
        for entry in _loaded_entries(hass):
            if entry.entry_id == entry_id:
                # thumb_path validates the name and checks the file exists.
                # That check touches the NAS share, so run it in the executor:
                # a slow or lost share must never stall the event loop.
                path = await hass.async_add_executor_job(
                    entry.runtime_data.library.thumb_path, name
                )
                if path:
                    return web.FileResponse(
                        path, headers={"Cache-Control": "private, max-age=86400"}
                    )
        return web.Response(status=404)
