"""ZeloLar Hub Connect : envoie l'état de Home Assistant au hub de supervision et exécute ses ordres de mise à jour."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError

from .const import DOMAIN
from .hub import HubConnector

PLATFORMS = ["sensor", "switch", "button", "update"]
SERVICE_PACKAGE = "telecharger_package"
SERVICE_DASHBOARD = "activer_dashboard"
SERVICE_INSTALL = "installer_package"
SERVICE_REVERT = "revenir_package_precedent"
SERVICE_BASE = "ajouter_integrations_base"
SERVICE_TUNNEL = "installer_tunnel"
SERVICE_DASH_UPDATE = "mettre_a_jour_dashboard"


async def _service_package(call: ServiceCall) -> dict:
    """Télécharge le package d'installation de chaque connecteur configuré. Aucun fichier n'est activé."""
    hass = call.hass
    return {entry_id: await hub.async_fetch_package() for entry_id, hub in hass.data.get(DOMAIN, {}).items()}


async def _service_dash_update(call: ServiceCall) -> dict:
    return {entry_id: await hub.async_update_dashboard(False) for entry_id, hub in call.hass.data.get(DOMAIN, {}).items()}


async def _service_dashboard(call: ServiceCall) -> dict:
    """Copie le tableau de bord du package déposé et le déclare (redémarrage nécessaire). Uniquement sur appel explicite."""
    return {entry_id: await hub.async_activate_dashboard() for entry_id, hub in call.hass.data.get(DOMAIN, {}).items()}


async def _service_revert(call: ServiceCall) -> dict:
    """Remet le package précédent (une étape en arrière). Exige confirmer: true ; redemarrer: true pour redémarrer ensuite."""
    if call.data.get("confirmer") is not True:
        raise ServiceValidationError("confirmer: true est obligatoire : le retour arrière modifie /config")
    return {entry_id: await hub.async_revert_package(call.data.get("redemarrer") is True) for entry_id, hub in call.hass.data.get(DOMAIN, {}).items()}


async def _service_install(call: ServiceCall) -> dict:
    """Installe le package déposé (sauvegarde, validation, retour arrière). Exige confirmer: true ; redemarrer: true pour redémarrer ensuite."""
    if call.data.get("confirmer") is not True:
        raise ServiceValidationError("confirmer: true est obligatoire : l'installation modifie /config (sauvegarde dans /config/zelolar_backup)")
    restart = call.data.get("redemarrer") is True
    return {entry_id: await hub.async_install_package(restart) for entry_id, hub in call.hass.data.get(DOMAIN, {}).items()}


async def _service_base(call: ServiceCall) -> dict:
    """Ajoute les intégrations de base sans identifiant (System Monitor, Uptime, Ping, Speedtest, DNS IP, Met.no) et renvoie le résultat de chacune."""
    return {entry_id: await hub.async_integrations_base() for entry_id, hub in call.hass.data.get(DOMAIN, {}).items()}


async def _service_tunnel(call: ServiceCall) -> dict:
    """Installe l'accès externe (add-on Cloudflared avec le jeton du hub). Exige confirmer: true ; afficher_commande_docker: true pour une installation Docker."""
    if call.data.get("confirmer") is not True:
        raise ServiceValidationError("confirmer: true est obligatoire : l'add-on Cloudflared est installé et démarré")
    show = call.data.get("afficher_commande_docker") is True
    return {entry_id: await hub.async_install_tunnel(show) for entry_id, hub in call.hass.data.get(DOMAIN, {}).items()}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hub = HubConnector(hass, entry)
    await hub.async_load()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = hub
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_reload))
    hub.start()
    if not hass.services.has_service(DOMAIN, SERVICE_PACKAGE):
        hass.services.async_register(DOMAIN, SERVICE_PACKAGE, _service_package, supports_response=SupportsResponse.OPTIONAL)
    if not hass.services.has_service(DOMAIN, SERVICE_DASHBOARD):
        hass.services.async_register(DOMAIN, SERVICE_DASHBOARD, _service_dashboard, supports_response=SupportsResponse.OPTIONAL)
    if not hass.services.has_service(DOMAIN, SERVICE_INSTALL):
        hass.services.async_register(DOMAIN, SERVICE_INSTALL, _service_install, supports_response=SupportsResponse.OPTIONAL)
    if not hass.services.has_service(DOMAIN, SERVICE_REVERT):
        hass.services.async_register(DOMAIN, SERVICE_REVERT, _service_revert, supports_response=SupportsResponse.OPTIONAL)
    if not hass.services.has_service(DOMAIN, SERVICE_BASE):
        hass.services.async_register(DOMAIN, SERVICE_BASE, _service_base, supports_response=SupportsResponse.OPTIONAL)
    if not hass.services.has_service(DOMAIN, SERVICE_DASH_UPDATE):
        hass.services.async_register(DOMAIN, SERVICE_DASH_UPDATE, _service_dash_update, supports_response=SupportsResponse.OPTIONAL)
    if not hass.services.has_service(DOMAIN, SERVICE_TUNNEL):
        hass.services.async_register(DOMAIN, SERVICE_TUNNEL, _service_tunnel, supports_response=SupportsResponse.OPTIONAL)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hub: HubConnector = hass.data[DOMAIN].pop(entry.entry_id)
    hub.stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
