"""Configuration dans l'interface de HA : adresse du hub, jeton."""
from __future__ import annotations

import json
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig

from .const import CONF_BACKUP, CONF_MAPPING, CONF_NAME_IGNORE, CONF_TOKEN, CONF_URL, DEFAULT_URL, DOMAIN
from .payload import build_payload


async def _validate(hass: HomeAssistant, url: str, token: str) -> str | None:
    """Envoie un vrai message : le hub répond 401 si le jeton est refusé. Renvoie une clé d'erreur ou None."""
    payload = build_payload(hass, {}, None, [])
    try:
        async with async_get_clientsession(hass).post(
            url, json=payload, headers={"Authorization": f"Bearer {token}"}, timeout=aiohttp.ClientTimeout(total=20)
        ) as resp:
            if resp.status == 401:
                return "invalid_auth"
            if resp.status == 403:
                return "disabled"
            if resp.status not in (200, 429):
                return "cannot_connect"
    except (aiohttp.ClientError, TimeoutError):
        return "cannot_connect"
    return None


class ZeloLarHubConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        errors: dict[str, str] = {}
        if user_input is not None:
            url, token = user_input[CONF_URL].strip(), user_input[CONF_TOKEN].strip()
            if not url.startswith("https://"):
                errors[CONF_URL] = "https_required"
            else:
                err = await _validate(self.hass, url, token)
                if err is None:
                    return self.async_create_entry(
                        title="ZeloLar Hub Connect", data={CONF_URL: url, CONF_TOKEN: token})
                errors["base"] = err
        schema = vol.Schema({
            vol.Required(CONF_URL, default=(user_input or {}).get(CONF_URL, DEFAULT_URL)): str,
            vol.Required(CONF_TOKEN): TextSelector(TextSelectorConfig(type="password")),
        })
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None):
        """Change l'adresse du hub (et, si on le souhaite, le jeton) sans recréer l'intégration."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            url = user_input[CONF_URL].strip()
            token = (user_input.get(CONF_TOKEN) or "").strip() or entry.data[CONF_TOKEN]
            if not url.startswith("https://"):
                errors[CONF_URL] = "https_required"
            else:
                err = await _validate(self.hass, url, token)
                if err is None:
                    self.hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_URL: url, CONF_TOKEN: token})
                    return self.async_abort(reason="reconfigure_successful")
                errors["base"] = err
        schema = vol.Schema({
            vol.Required(CONF_URL, default=(user_input or {}).get(CONF_URL, entry.data[CONF_URL])): str,
            vol.Optional(CONF_TOKEN): TextSelector(TextSelectorConfig(type="password")),
        })
        return self.async_show_form(step_id="reconfigure", data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> config_entries.OptionsFlow:
        return OptionsFlow()


class OptionsFlow(config_entries.OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            raw = (user_input.get(CONF_MAPPING) or "").strip()
            if raw:
                try:
                    if not isinstance(json.loads(raw), dict):
                        raise ValueError
                except ValueError:
                    errors[CONF_MAPPING] = "invalid_json"
            if not errors:
                return self.async_create_entry(data=user_input)
        cur = {**self.config_entry.options, **(user_input or {})}
        schema = vol.Schema({
            vol.Optional(CONF_MAPPING, default=cur.get(CONF_MAPPING, "")): TextSelector(TextSelectorConfig(multiline=True)),
            vol.Optional(CONF_BACKUP, default=cur.get(CONF_BACKUP, "")): str,
            vol.Optional(CONF_NAME_IGNORE, default=cur.get(CONF_NAME_IGNORE, "")): str,
        })
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
