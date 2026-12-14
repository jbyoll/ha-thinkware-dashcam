"""Config + options flow: camera IP, where to save, what to sync."""

from __future__ import annotations

import os
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from .api import ThinkwareClient, ThinkwareError
from .const import (
    CATEGORIES,
    CHANNELS,
    CONF_CATEGORIES,
    CONF_CHANNELS,
    CONF_FOLDER,
    CONF_HOST,
    CONF_INCIDENT_RETENTION_DAYS,
    CONF_MEDIA_DIR,
    CONF_NAME,
    CONF_ONEDRIVE_CATEGORIES,
    CONF_ONEDRIVE_ENTRY,
    CONF_RETENTION_DAYS,
    CONF_SCAN_INTERVAL,
    DEFAULT_CATEGORIES,
    DEFAULT_CHANNELS,
    DEFAULT_INCIDENT_RETENTION_DAYS,
    DEFAULT_MEDIA_DIR,
    DEFAULT_NAME,
    DEFAULT_ONEDRIVE_CATEGORIES,
    DEFAULT_RETENTION_DAYS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_RETENTION_DAYS,
    car_dir,
    folder_for,
)


def _options_schema(defaults: dict[str, Any]) -> vol.Schema:
    """Fields shared by the initial setup and the options dialog."""
    return vol.Schema(
        {
            vol.Required(
                CONF_MEDIA_DIR, default=defaults.get(CONF_MEDIA_DIR, DEFAULT_MEDIA_DIR)
            ): str,
            vol.Required(
                CONF_CATEGORIES,
                default=defaults.get(CONF_CATEGORIES, DEFAULT_CATEGORIES),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(CATEGORIES),
                    multiple=True,
                    translation_key=CONF_CATEGORIES,
                )
            ),
            vol.Required(
                CONF_CHANNELS, default=defaults.get(CONF_CHANNELS, DEFAULT_CHANNELS)
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=k, label=v)
                        for k, v in CHANNELS.items()
                    ],
                    multiple=True,
                )
            ),
            vol.Required(
                CONF_SCAN_INTERVAL,
                default=defaults.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            ): vol.All(vol.Coerce(int), vol.Range(min=30, max=3600)),
            # Retention: days to keep clips on the NAS (0 = keep forever).
            vol.Required(
                CONF_RETENTION_DAYS,
                default=defaults.get(CONF_RETENTION_DAYS, DEFAULT_RETENTION_DAYS),
            ): _days_selector(),
            vol.Required(
                CONF_INCIDENT_RETENTION_DAYS,
                default=defaults.get(
                    CONF_INCIDENT_RETENTION_DAYS, DEFAULT_INCIDENT_RETENTION_DAYS
                ),
            ): _days_selector(),
            # Optional off-site copy through HA's OneDrive integration.
            # Left empty = off (an Optional field with no default).
            vol.Optional(
                CONF_ONEDRIVE_ENTRY,
                description={"suggested_value": defaults.get(CONF_ONEDRIVE_ENTRY)},
            ): selector.ConfigEntrySelector(
                selector.ConfigEntrySelectorConfig(integration="onedrive")
            ),
            vol.Required(
                CONF_ONEDRIVE_CATEGORIES,
                default=defaults.get(CONF_ONEDRIVE_CATEGORIES, DEFAULT_ONEDRIVE_CATEGORIES),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(CATEGORIES),
                    multiple=True,
                    translation_key=CONF_CATEGORIES,
                )
            ),
        }
    )


def _days_selector() -> vol.All:
    """A whole number of days, 0 to MAX_RETENTION_DAYS, typed into a box."""
    return vol.All(
        selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=0,
                max=MAX_RETENTION_DAYS,
                step=1,
                mode=selector.NumberSelectorMode.BOX,
                unit_of_measurement="days",
            )
        ),
        vol.Coerce(int),
    )


async def _check_media_dir(hass: HomeAssistant, path: str) -> str | None:
    """Return an error key if HA may not or cannot write to ``path``."""
    if not os.path.isabs(path):
        return "media_dir_not_allowed"
    # is_allowed_path resolves the path on disk: worker thread, not the loop.
    if not await hass.async_add_executor_job(hass.config.is_allowed_path, path):
        return "media_dir_not_allowed"
    if not await hass.async_add_executor_job(os.path.isdir, path):
        return "media_dir_missing"
    return None


def _folder_in_use(hass: HomeAssistant, media_dir: str, folder: str, skip: str | None = None) -> bool:
    """True if another camera already saves into the same folder."""
    target = os.path.normpath(car_dir(media_dir, folder))
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.entry_id == skip:
            continue
        opts = {**entry.data, **entry.options}
        other = car_dir(opts.get(CONF_MEDIA_DIR, DEFAULT_MEDIA_DIR), opts.get(CONF_FOLDER))
        other = os.path.normpath(other)
        # Same folder, or one inside the other (a pre-v0.5 camera saving into
        # the top folder would see the new car's clips).
        if target == other or target.startswith(other + os.sep) or other.startswith(target + os.sep):
            return True
    return False


class ThinkwareConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a camera: needs it to be reachable once (car at home)."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            name = user_input[CONF_NAME].strip() or DEFAULT_NAME
            folder = folder_for(name)
            # Each car gets its own subfolder so clips never mix.
            user_input = {**user_input, CONF_NAME: name, CONF_FOLDER: folder}
            if err := await _check_media_dir(self.hass, user_input[CONF_MEDIA_DIR]):
                errors[CONF_MEDIA_DIR] = err
            elif _folder_in_use(self.hass, user_input[CONF_MEDIA_DIR], folder):
                errors[CONF_NAME] = "folder_in_use"
            else:
                try:
                    # A session start + device info proves it is a Thinkware cam.
                    async with ThinkwareClient(host) as client:
                        model, uuid = client.model, client.uuid
                except ThinkwareError:
                    # Usually just "the car is away". Offer to add it anyway.
                    self._pending = {**user_input, CONF_HOST: host}
                    return await self.async_step_offline()
                await self.async_set_unique_id(uuid or host)
                self._abort_if_unique_id_configured(updates={CONF_HOST: host})
                data = {**user_input, CONF_HOST: host, "model": model}
                return self.async_create_entry(title=name, data=data)

        defaults = user_input or {}
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=defaults.get(CONF_NAME, DEFAULT_NAME)): str,
                vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, vol.UNDEFINED)): str,
            }
        ).extend(
            _options_schema(user_input or {}).schema
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_offline(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Camera didn't answer: add it anyway, it syncs when the car is home."""
        host = self._pending[CONF_HOST]
        if user_input is not None:
            # The real uuid replaces this on first contact (see coordinator).
            await self.async_set_unique_id(f"host:{host}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=self._pending[CONF_NAME], data=self._pending
            )
        return self.async_show_form(
            step_id="offline",
            data_schema=vol.Schema({}),
            description_placeholders={"host": host},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ThinkwareOptionsFlow()


class ThinkwareOptionsFlow(OptionsFlow):
    """Change folder, categories, channels and poll interval later."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        current = {**self.config_entry.data, **self.config_entry.options}
        if user_input is not None:
            if err := await _check_media_dir(self.hass, user_input[CONF_MEDIA_DIR]):
                errors[CONF_MEDIA_DIR] = err
            elif _folder_in_use(
                self.hass,
                user_input[CONF_MEDIA_DIR],
                self.config_entry.data.get(CONF_FOLDER),
                skip=self.config_entry.entry_id,
            ):
                errors[CONF_MEDIA_DIR] = "folder_in_use"
            else:
                # A cleared OneDrive field is left out of the form data; store
                # None so it overrides a value given during setup.
                user_input.setdefault(CONF_ONEDRIVE_ENTRY, None)
                return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=_options_schema(user_input or current),
            errors=errors,
        )
