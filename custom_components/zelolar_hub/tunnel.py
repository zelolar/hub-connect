"""Accès externe : récupère le jeton du tunnel Cloudflare auprès du hub et installe l'add-on Cloudflared (Home Assistant OS).

Le jeton du tunnel est un secret : il n'est jamais journalisé ni renvoyé par les services (sauf commande Docker demandée explicitement).
Au mieux : toute erreur est rendue sous forme {ok: False, etape, error}, rien n'est annulé automatiquement (l'add-on reste installé)."""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

SUPERVISOR = "http://supervisor"
ADDON_REPO = "https://github.com/brenner-tobias/ha-addons"


class TunnelError(Exception):
    """Erreur lisible (étape + message)."""

    def __init__(self, etape: str, message: str):
        super().__init__(message)
        self.etape = etape


def tunnel_url(heartbeat_url: str) -> str:
    """Adresse de api/tunnel.php, à côté de api/heartbeat.php."""
    if heartbeat_url.endswith("heartbeat.php"):
        return heartbeat_url[: -len("heartbeat.php")] + "tunnel.php"
    return heartbeat_url.rstrip("/") + "/tunnel.php"


async def async_fetch_tunnel(session: aiohttp.ClientSession, heartbeat_url: str, token: str) -> dict[str, str]:
    """Demande au hub l'adresse et le jeton du tunnel de CETTE installation (authentifié par son jeton)."""
    try:
        async with session.get(tunnel_url(heartbeat_url), headers={"Authorization": f"Bearer {token}"}, timeout=aiohttp.ClientTimeout(total=20)) as r:
            try:
                data = await r.json(content_type=None)
            except (ValueError, aiohttp.ClientError):
                data = {}
            if r.status == 404:
                raise TunnelError("hub", str((data or {}).get("error") or "aucun accès externe pour cette installation : le créer dans la fiche du hub"))
            if r.status != 200 or not isinstance(data, dict) or not data.get("ok") or not data.get("token"):
                raise TunnelError("hub", str((data or {}).get("error") or f"hub : HTTP {r.status}"))
            return {"host": str(data.get("host", "")), "url": str(data.get("url", "")), "token": str(data["token"])}
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise TunnelError("hub", f"hub injoignable ({type(err).__name__})") from err


def supervisor_token() -> str:
    """Jeton du Supervisor (présent seulement sur Home Assistant OS / Supervised)."""
    return os.environ.get("SUPERVISOR_TOKEN", "")


async def _sup(session: aiohttp.ClientSession, sup_token: str, method: str, path: str, payload: dict | None = None, timeout: int = 60) -> tuple[int, Any]:
    """Appel de l'API du Supervisor ; renvoie (statut HTTP, corps JSON)."""
    try:
        async with session.request(method, SUPERVISOR + path, json=payload, headers={"Authorization": f"Bearer {sup_token}"}, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
            try:
                body = await r.json(content_type=None)
            except (ValueError, aiohttp.ClientError):
                body = {}
            return r.status, body
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise TunnelError("supervisor", f"Supervisor injoignable ({type(err).__name__})") from err


def _msg(body: Any, status: int) -> str:
    return str((body or {}).get("message") or f"HTTP {status}") if isinstance(body, dict) else f"HTTP {status}"


def _trouver(addons: list, installes: bool) -> dict | None:
    for a in addons or []:
        if isinstance(a, dict) and (str(a.get("slug", "")).endswith("_cloudflared") or str(a.get("name", "")).lower() == "cloudflared"):
            if not installes or a.get("installed") or a.get("version"):
                return a
    return None


async def async_install_addon(session: aiohttp.ClientSession, sup_token: str, tunnel_token: str) -> dict[str, Any]:
    """Installe (si besoin) l'add-on Cloudflared, lui donne le jeton du tunnel, le met en démarrage automatique et le lance."""
    if not sup_token:
        raise TunnelError("supervisor", "pas de Supervisor (Home Assistant en Docker) : installer cloudflared comme conteneur (voir le guide)")
    st, body = await _sup(session, sup_token, "GET", "/addons")
    slug = None
    if st == 200:
        a = _trouver(((body or {}).get("data") or {}).get("addons", []), installes=True)
        slug = a.get("slug") if a else None
    if not slug:
        await _sup(session, sup_token, "POST", "/store/repositories", {"repository": ADDON_REPO})   # déjà présent : sans conséquence
        await _sup(session, sup_token, "POST", "/store/reload")
        st, body = await _sup(session, sup_token, "GET", "/store/addons")
        if st != 200:
            raise TunnelError("depot", f"magasin d'add-ons : {_msg(body, st)}")
        a = _trouver(((body or {}).get("data") or {}).get("addons", []), installes=False)
        if not a:
            raise TunnelError("depot", "add-on Cloudflared introuvable dans le magasin (dépôt non ajouté ?)")
        slug = str(a["slug"])
        st, body = await _sup(session, sup_token, "POST", f"/store/addons/{slug}/install", timeout=900)
        if st != 200:
            raise TunnelError("installation", f"installation de l'add-on : {_msg(body, st)}")
    st, body = await _sup(session, sup_token, "POST", f"/addons/{slug}/options", {"options": {"tunnel_token": tunnel_token}, "boot": "auto"})
    if st != 200:
        raise TunnelError("options", f"réglage de l'add-on : {_msg(body, st)}")
    st, body = await _sup(session, sup_token, "POST", f"/addons/{slug}/restart", timeout=120)
    if st != 200:
        st, body = await _sup(session, sup_token, "POST", f"/addons/{slug}/start", timeout=120)
        if st != 200:
            raise TunnelError("demarrage", f"démarrage de l'add-on : {_msg(body, st)}")
    return {"addon": slug}


def docker_command(tunnel_token: str) -> str:
    """Commande pour une installation Docker (à ne montrer que sur demande explicite : elle contient le jeton)."""
    return f"docker run -d --name cloudflared --restart unless-stopped --network host cloudflare/cloudflared:latest tunnel --no-autoupdate run --token {tunnel_token}"
