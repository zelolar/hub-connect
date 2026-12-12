"""Agent de sauvegarde « ZeloLar » : copie distante des sauvegardes de Home Assistant sur le hub (option « Sauvegarde ZeloLar » de la fiche).

La sauvegarde native de HA reste toujours en place. Cet agent n'existe (et n'est ajouté à la planification) que si le hub l'a activé pour cette
installation. Les archives partent chiffrées (mot de passe de sauvegarde propre à l'installation) : le hub ne stocke que des fichiers illisibles.
Envoi par morceaux (reprise côté hub), empreinte contrôlée, le hub conserve les 3 dernières copies.
"""
from __future__ import annotations

import hashlib
import logging
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

try:
    from homeassistant.components.backup import AgentBackup, BackupAgent, BackupAgentError
except ImportError:   # HA sans le composant de sauvegarde à agents : le plugin reste inerte
    AgentBackup = BackupAgent = None   # type: ignore[assignment,misc]
    BackupAgentError = Exception       # type: ignore[assignment,misc]
try:
    from homeassistant.components.backup import BackupNotFound
except ImportError:
    BackupNotFound = BackupAgentError  # type: ignore[assignment,misc]

from .const import CONF_TOKEN, CONF_URL, DOMAIN

_LOGGER = logging.getLogger(__name__)
CHUNK = 4 * 1024 * 1024
LISTENERS = f"{DOMAIN}_backup_listeners"


def backup_url(heartbeat_url: str) -> str:
    """Adresse de api/backup.php, à côté de api/heartbeat.php."""
    if heartbeat_url.endswith("heartbeat.php"):
        return heartbeat_url[: -len("heartbeat.php")] + "backup.php"
    return heartbeat_url.rstrip("/") + "/backup.php"


def agent_id(entry_id: str) -> str:
    return f"{DOMAIN}.{entry_id}"


def _meta(backup: Any) -> dict:
    fn = getattr(backup, "as_dict", None) or getattr(backup, "to_dict", None)
    return dict(fn()) if fn else {}


if BackupAgent is not None:

    class ZeloLarBackupAgent(BackupAgent):
        """Une copie distante par installation (un seul hub)."""

        domain = DOMAIN

        def __init__(self, hass: HomeAssistant, entry_id: str, url: str, token: str) -> None:
            self._hass = hass
            self._url = backup_url(url)
            self._headers = {"Authorization": f"Bearer {token}"}
            self.name = "ZeloLar (hub)"
            self.unique_id = entry_id

        @property
        def _session(self) -> aiohttp.ClientSession:
            return async_get_clientsession(self._hass)

        async def _json(self, method: str, op: str, timeout: int = 60, **params: Any) -> tuple[int, dict]:
            async with self._session.request(method, self._url, params={"op": op, **params}, headers=self._headers,
                                             timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                try:
                    body = await resp.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError):
                    body = {}
                return resp.status, body if isinstance(body, dict) else {}

        async def async_upload_backup(self, *, open_stream: Callable[[], Coroutine[Any, Any, AsyncIterator[bytes]]], backup: AgentBackup, **kwargs: Any) -> None:
            bid, total = backup.backup_id, int(backup.size)
            sha, off, buf = hashlib.sha256(), 0, bytearray()
            try:
                stream = await open_stream()

                async def push(data: bytes) -> None:
                    nonlocal off
                    for attempt in range(4):
                        try:
                            async with self._session.post(self._url, params={"op": "put", "id": bid, "off": off, "total": total}, data=data, headers=self._headers,
                                                          timeout=aiohttp.ClientTimeout(total=300)) as resp:
                                body = await resp.json(content_type=None) if resp.content_type == "application/json" else {}
                                if resp.status == 200:
                                    off += len(data)
                                    return
                                if resp.status == 409 and int(body.get("size", -1)) == off + len(data):   # le morceau était déjà arrivé
                                    off += len(data)
                                    return
                                if resp.status in (403, 507):
                                    raise BackupAgentError(f"hub : {body.get('error', resp.status)}")
                        except (aiohttp.ClientError, TimeoutError):
                            pass
                    raise BackupAgentError("hub injoignable pendant l'envoi de la sauvegarde")

                async for piece in stream:
                    sha.update(piece)
                    buf.extend(piece)
                    while len(buf) >= CHUNK:
                        await push(bytes(buf[:CHUNK]))
                        del buf[:CHUNK]
                if buf:
                    await push(bytes(buf))
                async with self._session.post(self._url, params={"op": "done", "id": bid}, headers=self._headers, timeout=aiohttp.ClientTimeout(total=300),
                                              json={"size": off, "sha256": sha.hexdigest(), "meta": _meta(backup)}) as resp:
                    if resp.status != 200:
                        raise BackupAgentError(f"hub : envoi refusé (HTTP {resp.status})")
            except BackupAgentError:
                raise
            except Exception as err:   # noqa: BLE001
                raise BackupAgentError(f"envoi vers le hub impossible : {type(err).__name__}") from err

        async def async_list_backups(self, **kwargs: Any) -> list[AgentBackup]:
            try:
                status, body = await self._json("GET", "list")
            except (aiohttp.ClientError, TimeoutError) as err:
                raise BackupAgentError("hub injoignable") from err
            if status != 200:
                raise BackupAgentError(f"hub : HTTP {status}")
            out = []
            for item in body.get("backups", []):
                try:
                    out.append(AgentBackup.from_dict(item["meta"]))
                except Exception:   # noqa: BLE001 : métadonnées illisibles : copie ignorée
                    continue
            return out

        async def async_get_backup(self, backup_id: str, **kwargs: Any) -> AgentBackup:
            for b in await self.async_list_backups():
                if b.backup_id == backup_id:
                    return b
            raise BackupNotFound(f"sauvegarde {backup_id} introuvable sur le hub")

        async def async_delete_backup(self, backup_id: str, **kwargs: Any) -> None:
            try:
                await self._json("POST", "del", id=backup_id)
            except (aiohttp.ClientError, TimeoutError) as err:
                raise BackupAgentError("hub injoignable") from err

        async def async_download_backup(self, backup_id: str, **kwargs: Any) -> AsyncIterator[bytes]:
            known = await self.async_get_backup(backup_id)

            async def reader() -> AsyncIterator[bytes]:
                off, size = 0, int(known.size)
                while off < size:
                    async with self._session.get(self._url, params={"op": "get", "id": backup_id, "off": off, "len": CHUNK}, headers=self._headers,
                                                 timeout=aiohttp.ClientTimeout(total=300)) as resp:
                        if resp.status != 200:
                            raise BackupAgentError(f"hub : lecture refusée (HTTP {resp.status})")
                        data = await resp.read()
                    if not data:
                        raise BackupAgentError("hub : lecture interrompue")
                    off += len(data)
                    yield data

            return reader()


async def async_get_backup_agents(hass: HomeAssistant, **kwargs: Any) -> list:
    """Un agent par connecteur dont l'option « Sauvegarde ZeloLar » est cochée dans la fiche du hub."""
    if BackupAgent is None:
        return []
    return [ZeloLarBackupAgent(hass, eid, hub.entry.data[CONF_URL], hub.entry.data[CONF_TOKEN])
            for eid, hub in hass.data.get(DOMAIN, {}).items() if getattr(hub, "save_hub", False)]


@callback
def async_register_backup_agents_listener(hass: HomeAssistant, *, listener: Callable[[], None], **kwargs: Any) -> Callable[[], None]:
    """HA est prévenu quand l'option change (l'agent apparaît ou disparaît sans redémarrage)."""
    hass.data.setdefault(LISTENERS, []).append(listener)

    @callback
    def remove() -> None:
        try:
            hass.data.get(LISTENERS, []).remove(listener)
        except ValueError:
            pass

    return remove


@callback
def notify_listeners(hass: HomeAssistant) -> None:
    for listener in list(hass.data.get(LISTENERS, [])):
        listener()
