"""Capteur « Dernier envoi » : ok ou erreur, avec la raison et les ordres reçus."""
from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONNECTOR_VERSION, DOMAIN, SIGNAL_UPDATE
from .hub import HubConnector


def device_info(entry: ConfigEntry) -> DeviceInfo:
    return DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name="ZeloLar Hub Connect", manufacturer="ZeloLar",
                      model="Connecteur du hub de supervision", sw_version=CONNECTOR_VERSION)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    hub = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([LastSendSensor(hub, entry), InstallStateSensor(hub, entry), TunnelStateSensor(hub, entry)])


class LastSendSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "last_send"
    _attr_should_poll = False

    def __init__(self, hub: HubConnector, entry: ConfigEntry) -> None:
        self._hub = hub
        self._attr_unique_id = f"{entry.entry_id}_last_send"
        self._attr_device_info = device_info(entry)

    @property
    def native_value(self) -> str:
        return self._hub.last["state"]

    @property
    def extra_state_attributes(self) -> dict:
        return {"error": self._hub.last["error"], "ts": self._hub.last["ts"], "commands": self._hub.last["commands"], "package": self._hub.package or None}

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._refresh))

    @callback
    def _refresh(self) -> None:
        self.async_write_ha_state()


class InstallStateSensor(SensorEntity):
    """Avancement de l'installation du package : inactif, en cours, installé : redémarrer HA, annulé ou erreur."""
    _attr_has_entity_name = True
    _attr_translation_key = "install_state"
    _attr_icon = "mdi:package-variant-closed-check"
    _attr_should_poll = False

    def __init__(self, hub: HubConnector, entry: ConfigEntry) -> None:
        self._hub = hub
        self._attr_unique_id = f"{entry.entry_id}_install_state"
        self._attr_device_info = device_info(entry)

    @property
    def native_value(self) -> str:
        return self._hub.install["state"]

    @property
    def extra_state_attributes(self) -> dict:
        return {"detail": self._hub.install["detail"], "ts": self._hub.install["ts"], "package": self._hub.package.get("name")}

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._refresh))

    @callback
    def _refresh(self) -> None:
        self.async_write_ha_state()


class TunnelStateSensor(SensorEntity):
    """Résultat de l'installation de l'accès externe : inactif, en cours, installé (add-on démarré / arrêté) ou erreur (étape)."""
    _attr_has_entity_name = True
    _attr_translation_key = "tunnel_state"
    _attr_icon = "mdi:cloud-lock-outline"
    _attr_should_poll = False

    def __init__(self, hub: HubConnector, entry: ConfigEntry) -> None:
        self._hub = hub
        self._attr_unique_id = f"{entry.entry_id}_tunnel_state"
        self._attr_device_info = device_info(entry)

    @property
    def native_value(self) -> str:
        r = getattr(self._hub, "tunnel_result", None) or {}
        if not r:
            return "inactif"
        if r.get("etat") == "en cours":
            return "en cours"
        if r.get("ok"):
            return "installé : " + str(r.get("addon_etat") or "état inconnu")
        return "erreur : " + str(r.get("etape") or "inconnue")

    @property
    def extra_state_attributes(self) -> dict:
        r = getattr(self._hub, "tunnel_result", None) or {}
        return {k: r.get(k) for k in ("error", "etape", "host", "addon", "addon_etat", "addon_journal", "ts") if r.get(k) is not None}

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._refresh))

    @callback
    def _refresh(self) -> None:
        self.async_write_ha_state()
