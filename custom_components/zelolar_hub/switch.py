"""Interrupteur « Autoriser les ordres de mise à jour » : coupé, aucun ordre du hub n'est exécuté (coupé par défaut)."""
from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_UPDATE
from .hub import HubConnector
from .sensor import device_info


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([OrdersSwitch(hass.data[DOMAIN][entry.entry_id], entry)])


class OrdersSwitch(SwitchEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "orders"
    _attr_icon = "mdi:shield-check"
    _attr_should_poll = False

    def __init__(self, hub: HubConnector, entry: ConfigEntry) -> None:
        self._hub = hub
        self._attr_unique_id = f"{entry.entry_id}_orders"
        self._attr_device_info = device_info(entry)

    @property
    def is_on(self) -> bool:
        return self._hub.orders_enabled

    async def async_turn_on(self, **kwargs) -> None:
        await self._hub.async_set_orders(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._hub.async_set_orders(False)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._refresh))

    @callback
    def _refresh(self) -> None:
        self.async_write_ha_state()
