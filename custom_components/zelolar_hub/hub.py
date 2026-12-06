"""Moteur : envoie l'état au hub toutes les 5 minutes et exécute ses ordres de mise à jour (liste blanche)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import timedelta
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store

from .const import (CONF_BACKUP, CONF_MAPPING, CONF_NAME_IGNORE, CONF_PROFILE, CONF_TOKEN, CONF_URL, MAX_COMMANDS,
                    RESULT_SETTLE, SEND_INTERVAL, SIGNAL_UPDATE, START_DELAY, DOMAIN)
from .payload import build_payload, repair_titles

_LOGGER = logging.getLogger(__name__)
_UPDATE_ID = re.compile(r"^update\.[a-z0-9_]{1,80}$")


def options_from_entry(entry: ConfigEntry) -> dict[str, Any]:
    """Réglages utiles à la construction du message (le JSON de la table personnalisée est lu ici)."""
    opts = {**entry.options}
    out: dict[str, Any] = {"profile": opts.get(CONF_PROFILE, "none"), "name_ignore": opts.get(CONF_NAME_IGNORE) or ""}
    raw = (opts.get(CONF_MAPPING) or "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                out["mapping_dict"] = parsed
        except ValueError:
            _LOGGER.warning("Table personnalisée illisible : ignorée")
    backup = [e.strip() for e in (opts.get(CONF_BACKUP) or "").split(",") if e.strip()]
    if backup:
        out["backup_list"] = backup
    return out


class HubConnector:
    """Un connecteur par installation."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self._store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
        self._lock = asyncio.Lock()          # un seul envoi à la fois
        self._cmd_lock = asyncio.Lock()      # les ordres s'exécutent l'un après l'autre
        self.boot_ts: float = time.time()
        self.results: list[dict] = []
        self.orders_enabled = False
        self.last: dict[str, Any] = {"state": "en attente", "error": None, "ts": None, "commands": []}
        self._unsubs: list = []

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.orders_enabled = bool(data.get("orders", False))
        self.results = list(data.get("results", []))[-3:]
        # Au démarrage de HA : nouvelle heure de démarrage. Après un simple rechargement : on garde l'ancienne.
        if self.hass.state == CoreState.running and data.get("boot"):
            self.boot_ts = float(data["boot"])
        else:
            self.boot_ts = time.time()
            await self._save()

    async def _save(self) -> None:
        await self._store.async_save({"boot": self.boot_ts, "orders": self.orders_enabled, "results": self.results[-3:]})

    async def async_set_orders(self, enabled: bool) -> None:
        self.orders_enabled = enabled
        await self._save()
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    @callback
    def start(self) -> None:
        @callback
        def _started(_hass) -> None:
            self._unsubs.append(async_call_later(self.hass, START_DELAY, self._first))
            self._unsubs.append(async_track_time_interval(self.hass, self._tick, timedelta(seconds=SEND_INTERVAL)))
        self._unsubs.append(async_at_started(self.hass, _started))

    @callback
    def stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    async def _first(self, _now) -> None:
        await self.async_send()

    async def _tick(self, _now) -> None:
        await self.async_send()

    async def async_send(self) -> None:
        """Envoie l'état. Les ordres reçus sont exécutés en tâche de fond."""
        async with self._lock:
            payload = build_payload(self.hass, options_from_entry(self.entry), self.boot_ts, self.results, await repair_titles(self.hass))
            headers = {"Authorization": f"Bearer {self.entry.data[CONF_TOKEN]}"}
            commands: list[dict] = []
            try:
                async with async_get_clientsession(self.hass).post(
                    self.entry.data[CONF_URL], json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=20)
                ) as resp:
                    try:
                        data = await resp.json(content_type=None)
                    except (ValueError, aiohttp.ContentTypeError):
                        data = {}
                    if not isinstance(data, dict):
                        data = {}
                    ok = bool(data.get("ok")) and resp.status == 200
                    commands = data.get("commands") or [] if ok else []
                    self.last = {"state": "ok" if ok else "erreur", "error": None if ok else (data.get("error") or f"HTTP {resp.status}"),
                                 "ts": data.get("ts"), "commands": commands}
            except (aiohttp.ClientError, asyncio.TimeoutError) as err:
                self.last = {"state": "erreur", "error": f"{type(err).__name__}", "ts": None, "commands": []}
                _LOGGER.debug("Envoi au hub impossible : %s", err)
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)
        if commands:
            self.entry.async_create_background_task(self.hass, self._run_commands(commands), "zelolar_hub_commands")

    async def _run_commands(self, commands: list[dict]) -> None:
        """Seules ces actions sont exécutées : installer une mise à jour proposée (update.*) et redémarrer HA."""
        async with self._cmd_lock:
            for cmd in commands[:MAX_COMMANDS]:
                if not self.orders_enabled or not isinstance(cmd, dict):
                    continue
                try:
                    cid = int(cmd.get("id"))
                except (TypeError, ValueError):
                    continue
                action = cmd.get("action")
                if action == "install":
                    eid = cmd.get("entity_id")
                    st = self.hass.states.get(eid) if isinstance(eid, str) and _UPDATE_ID.match(eid) else None
                    if st is None or st.state != "on":
                        continue          # pas de mise à jour réellement proposée : rien à faire
                    try:
                        await self.hass.services.async_call(
                            "update", "install", {"entity_id": eid, "backup": bool(cmd.get("backup"))}, blocking=True)
                    except Exception as err:  # noqa: BLE001 - le résultat est rapporté au hub
                        _LOGGER.warning("Installation de %s refusée : %s", eid, err)
                    after = self.hass.states.get(eid)
                    self.results = (self.results + [{"id": cid, "ok": not (after and after.state == "on")}])[-3:]
                    await self._save()
                    await asyncio.sleep(RESULT_SETTLE)
                    await self.async_send()
                elif action == "restart":
                    await self.hass.services.async_call("homeassistant", "restart", blocking=False)
