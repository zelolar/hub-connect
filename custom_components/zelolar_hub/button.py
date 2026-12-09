"""Bouton « Installer le package ZeloLar » : visible seulement si le hub a fourni un package pour cette installation. L'appui est la confirmation."""
from __future__ import annotations

import time

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_UPDATE
from .hub import HubConnector
from .sensor import device_info


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    hub = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([InstallPackageButton(hub, entry), InstallTunnelButton(hub, entry), UpdateDashboardButton(hub, entry)])


class InstallPackageButton(ButtonEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "install_package"
    _attr_icon = "mdi:package-down"
    _attr_should_poll = False

    def __init__(self, hub: HubConnector, entry: ConfigEntry) -> None:
        self._hub = hub
        self._attr_unique_id = f"{entry.entry_id}_install_package"
        self._attr_device_info = device_info(entry)

    @property
    def available(self) -> bool:
        return bool(self._hub.package.get("name")) and bool(self._hub.package.get("sha256"))

    @property
    def extra_state_attributes(self) -> dict:
        return {"package": self._hub.package.get("name"), "installe_ts": self._hub.package.get("installed_ts")}

    async def async_press(self) -> None:
        """Installe puis redémarre Home Assistant si tout est valide (l'appui sur le bouton est la confirmation) ; en cas d'échec ou d'annulation, rien ne redémarre. Le résultat (fichiers, conflits, sauvegarde) est dans le journal et l'attribut du capteur « Dernier envoi »."""
        res = await self._hub.async_install_package(False)
        self._hub.package = {**self._hub.package, "install_result": {k: res.get(k) for k in ("ok", "error", "note", "sauvegarde", "conflits", "secrets_ajoutes")}}
        await self._hub._save()   # noqa: SLF001
        if res.get("ok"):
            self._hub._set_install("redémarrage en cours", "Home Assistant redémarre pour activer le package")   # noqa: SLF001
            await self.hass.services.async_call("homeassistant", "restart", blocking=False)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._refresh))

    @callback
    def _refresh(self) -> None:
        self.async_write_ha_state()


class InstallTunnelButton(ButtonEntity):
    """Bouton « Installer l'accès externe ZeloLar » : l'appui est la confirmation (add-on Cloudflared installé et démarré, HA OS)."""
    _attr_has_entity_name = True
    _attr_translation_key = "install_tunnel"
    _attr_icon = "mdi:cloud-lock"
    _attr_should_poll = False

    def __init__(self, hub: HubConnector, entry: ConfigEntry) -> None:
        self._hub = hub
        self._attr_unique_id = f"{entry.entry_id}_install_tunnel"
        self._attr_device_info = device_info(entry)

    @property
    def available(self) -> bool:
        return bool(self._hub.tunnel_ready)

    @property
    def extra_state_attributes(self) -> dict:
        return dict(getattr(self._hub, "tunnel_result", None) or {})

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._refresh))

    @callback
    def _refresh(self) -> None:
        self.async_write_ha_state()

    async def async_press(self) -> None:
        """Même action que le service installer_tunnel ; le résultat (sans secret) reste en attribut du bouton et dans le capteur « Accès externe »."""
        self._hub.tunnel_result = {"ok": None, "etat": "en cours"}
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)
        res = await self._hub.async_install_tunnel(False)
        self._hub.tunnel_result = {k: res.get(k) for k in ("ok", "etape", "error", "host", "url", "addon", "addon_etat", "addon_journal")} | {"etat": "terminé", "ts": int(time.time())}
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)


class UpdateDashboardButton(ButtonEntity):
    """Bouton « Mettre à jour le tableau de bord ZeloLar » : actif seulement quand le hub sert une version différente de celle installée."""
    _attr_has_entity_name = True
    _attr_translation_key = "update_dashboard"
    _attr_icon = "mdi:view-dashboard-edit"
    _attr_should_poll = False

    def __init__(self, hub: HubConnector, entry: ConfigEntry) -> None:
        self._hub = hub
        self._attr_unique_id = f"{entry.entry_id}_update_dashboard"
        self._attr_device_info = device_info(entry)

    @property
    def available(self) -> bool:
        return bool(self._hub.dashboard_outdated)

    @property
    def extra_state_attributes(self) -> dict:
        r = dict(getattr(self._hub, "dash_result", None) or {})
        return {k: r.get(k) for k in ("ok", "error", "note", "auto", "ts") if r.get(k) is not None}

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._refresh))

    @callback
    def _refresh(self) -> None:
        self.async_write_ha_state()

    async def async_press(self) -> None:
        await self._hub.async_update_dashboard(False)
