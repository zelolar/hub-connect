"""Mise à jour « Package ZeloLar » : visible dans Paramètres > Mises à jour quand les packs de l'installation ont changé sur le hub.
Installer = installer le package puis redémarrer Home Assistant (même chose que le bouton « Installer le package ZeloLar », avec redémarrage)."""
from __future__ import annotations

from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_UPDATE
from .hub import HubConnector
from .package import empreinte_differente
from .sensor import device_info


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    hub = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([PackageUpdate(hub, entry)])


class PackageUpdate(UpdateEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "package"
    _attr_title = "Package ZeloLar"
    _attr_icon = "mdi:package-variant"
    _attr_should_poll = False
    _attr_supported_features = UpdateEntityFeature.INSTALL

    def __init__(self, hub: HubConnector, entry: ConfigEntry) -> None:
        self._hub = hub
        self._attr_unique_id = f"{entry.entry_id}_package_update"
        self._attr_device_info = device_info(entry)

    @property
    def available(self) -> bool:
        return bool(self._hub.pkg_hub or self._hub.package_installed_version)

    @property
    def installed_version(self) -> str | None:
        # package installé avant 0.9.46 : somme inconnue -> affiché « à mettre à jour » dès que le hub sert un package
        return self._hub.package_installed_version or ("inconnue" if self._hub.pkg_hub else None)

    @property
    def latest_version(self) -> str | None:
        return self._hub.package_latest_version or self._hub.package_installed_version or None

    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        # « n°5 · 00c5934b » : seule l'empreinte (après « · ») décide ; « différent » = à réinstaller
        return empreinte_differente(latest_version, installed_version)

    @property
    def release_summary(self) -> str | None:
        n = self._hub.pkg_name_hub
        return ("Packs de l'installation modifiés : " + n + ". " if n else "") + "Home Assistant redémarre après l'installation."

    @property
    def in_progress(self) -> bool:
        return self._hub.install.get("state") == "en cours"

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._refresh))

    @callback
    def _refresh(self) -> None:
        self.async_write_ha_state()

    async def async_install(self, version: str | None, backup: bool, **kwargs) -> None:
        res = await self._hub.async_install_package(restart=True)
        if not res.get("ok"):
            raise HomeAssistantError(str(res.get("error") or "installation du package impossible"))
