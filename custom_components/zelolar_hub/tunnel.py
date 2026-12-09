"""Accès externe : récupère le jeton du tunnel Cloudflare auprès du hub et installe l'add-on Cloudflared (Home Assistant OS).

Le jeton du tunnel est un secret : il n'est jamais journalisé ni renvoyé par les services (sauf commande Docker demandée explicitement).
Au mieux : toute erreur est rendue sous forme {ok: False, etape, error}, rien n'est annulé automatiquement (l'add-on reste installé)."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

SUPERVISOR = "http://supervisor"
ADDON_REPO = "https://github.com/brenner-tobias/ha-addons"
SETTLE = 8   # secondes d'attente après le démarrage de l'add-on, avant de lire son journal


def redact(text: str, secret: str = "") -> str:
    """Masque tout ce qui ressemble à un jeton (celui du tunnel, tout eyJ…, tout en-tête Bearer)."""
    if secret:
        text = text.replace(secret, "[masqué]")
    text = re.sub(r"eyJ[A-Za-z0-9_\-=.]{20,}", "[masqué]", text)
    return re.sub(r"Bearer\s+\S+", "Bearer [masqué]", text)


def _step(trace: list | None, etape: str, ok: bool, detail: str = "", secret: str = "") -> None:
    """Ajoute une ligne à la trace renvoyée par le service (jamais de secret)."""
    if trace is not None:
        trace.append(f"{time.strftime('%H:%M:%S')} {'OK ' if ok else 'ERR'} {etape}" + (f" — {redact(detail, secret)[:300]}" if detail else ""))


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


async def async_fetch_tunnel(session: aiohttp.ClientSession, heartbeat_url: str, token: str, trace: list | None = None) -> dict[str, str]:
    """Demande au hub l'adresse et le jeton du tunnel de CETTE installation (authentifié par son jeton)."""
    try:
        async with session.get(tunnel_url(heartbeat_url), headers={"Authorization": f"Bearer {token}"}, timeout=aiohttp.ClientTimeout(total=20)) as r:
            try:
                data = await r.json(content_type=None)
            except (ValueError, aiohttp.ClientError):
                data = {}
            if r.status == 404:
                _step(trace, f"hub GET {tunnel_url(heartbeat_url)}", False, f"HTTP 404 : {(data or {}).get('error', '')}")
                raise TunnelError("hub", str((data or {}).get("error") or "aucun accès externe pour cette installation : le créer dans la fiche du hub"))
            if r.status != 200 or not isinstance(data, dict) or not data.get("ok") or not data.get("token"):
                _step(trace, f"hub GET {tunnel_url(heartbeat_url)}", False, f"HTTP {r.status} : {(data or {}).get('error', '') if isinstance(data, dict) else 'réponse illisible'}")
                raise TunnelError("hub", str((data or {}).get("error") or f"hub : HTTP {r.status}"))
            _step(trace, f"hub GET {tunnel_url(heartbeat_url)}", True, f"HTTP 200, adresse {data.get('host', '')}, jeton reçu (non affiché)")
            return {"host": str(data.get("host", "")), "url": str(data.get("url", "")), "token": str(data["token"])}
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        _step(trace, f"hub GET {tunnel_url(heartbeat_url)}", False, f"injoignable : {type(err).__name__} {err}")
        raise TunnelError("hub", f"hub injoignable ({type(err).__name__})") from err


async def async_report_port(session: aiohttp.ClientSession, heartbeat_url: str, token: str, port: int, trace: list | None = None) -> str:
    """Annonce au hub le port réel de HA (80 sur une HA OS neuve depuis 2026.8, 8123 sinon) pour que la route du tunnel pointe au bon endroit.
    Renvoie l'adresse du service retenue par le hub, ou '' en cas d'échec (consigné dans la trace ; n'interrompt pas l'installation)."""
    try:
        async with session.post(tunnel_url(heartbeat_url), json={"port": port}, headers={"Authorization": f"Bearer {token}"}, timeout=aiohttp.ClientTimeout(total=30)) as r:
            try:
                data = await r.json(content_type=None)
            except (ValueError, aiohttp.ClientError):
                data = {}
            ok = r.status == 200 and isinstance(data, dict) and data.get("ok")
            svc = str((data or {}).get("service", "")) if isinstance(data, dict) else ""
            _step(trace, f"hub POST {tunnel_url(heartbeat_url)} (port {port})", bool(ok), f"HTTP {r.status}, le tunnel pointe sur {svc}" if ok else f"HTTP {r.status}")
            return svc if ok else ""
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        _step(trace, f"hub POST {tunnel_url(heartbeat_url)} (port {port})", False, f"injoignable : {type(err).__name__} {err}")
        return ""


def _socket() -> str:
    """Socket Unix du Supervisor (Home Assistant 2026.x : remplace l'appel réseau avec SUPERVISOR_TOKEN, qui cessera de fonctionner en 2027.6.0)."""
    return os.environ.get("SUPERVISOR_SOCKET", "")


def supervisor_token() -> str:
    """Indique la présence du Supervisor (HA OS / Supervised) : « socket » si le socket Unix existe, sinon l'ancien jeton (anciennes versions de HA), sinon vide (HA Container)."""
    return "socket" if _socket() else os.environ.get("SUPERVISOR_TOKEN", "")


async def _lire(r: aiohttp.ClientResponse, text: bool):
    if text:
        return await r.text()
    try:
        return await r.json(content_type=None)
    except (ValueError, aiohttp.ClientError):
        return {}


async def _sup_raw(session: aiohttp.ClientSession, sup_token: str, method: str, path: str, payload: dict | None, timeout: int, text: bool):
    """Un appel au Supervisor : par le socket Unix si présent (http://localhost, sans en-tête d'autorisation), sinon par le réseau avec l'ancien jeton."""
    tmo = aiohttp.ClientTimeout(total=timeout)
    sock = _socket()
    if sock:
        async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=sock)) as s:
            async with s.request(method, "http://localhost" + path, json=payload, timeout=tmo) as r:
                return r.status, await _lire(r, text)
    async with session.request(method, SUPERVISOR + path, json=payload, headers={"Authorization": f"Bearer {sup_token}"}, timeout=tmo) as r:
        return r.status, await _lire(r, text)


async def _sup(session: aiohttp.ClientSession, sup_token: str, method: str, path: str, payload: dict | None = None, timeout: int = 60) -> tuple[int, Any]:
    """Appel de l'API du Supervisor ; renvoie (statut HTTP, corps JSON)."""
    try:
        return await _sup_raw(session, sup_token, method, path, payload, timeout, False)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as err:
        raise TunnelError("supervisor", f"Supervisor injoignable ({type(err).__name__})") from err


async def _sup_text(session: aiohttp.ClientSession, sup_token: str, path: str) -> str:
    """Appel du Supervisor dont la réponse est du texte brut (journaux d'un add-on)."""
    st, txt = await _sup_raw(session, sup_token, "GET", path, None, 20, True)
    return txt if st == 200 else f"(HTTP {st})"


def _msg(body: Any, status: int) -> str:
    m = str((body or {}).get("message") or f"HTTP {status}") if isinstance(body, dict) else f"HTTP {status}"
    return re.sub(r"'tunnel_token': '[^']*'", "'tunnel_token': '***'", m)


def _trouver(addons: list, installes: bool) -> dict | None:
    for a in addons or []:
        if isinstance(a, dict) and (str(a.get("slug", "")).endswith("_cloudflared") or str(a.get("name", "")).lower() == "cloudflared"):
            if not installes or a.get("installed") or a.get("version"):
                return a
    return None


async def async_install_addon(session: aiohttp.ClientSession, sup_token: str, tunnel_token: str, trace: list | None = None) -> dict[str, Any]:
    """Installe (si besoin) l'add-on Cloudflared, lui donne le jeton du tunnel, le met en démarrage automatique et le lance.
    Chaque appel au Supervisor est consigné dans `trace` (méthode, chemin, statut, message : jamais de jeton) ; le résultat contient l'état
    de l'add-on et la fin de son journal pour diagnostiquer sans aller-retour."""
    if not sup_token:
        _step(trace, "Supervisor", False, "absent (HA Container)")
        raise TunnelError("supervisor", "pas de Supervisor (HA Container) : pas d'add-ons, installer cloudflared comme conteneur (voir le guide)")

    async def call(method: str, path: str, payload: dict | None = None, timeout: int = 60) -> tuple[int, Any]:
        t0 = time.monotonic()
        try:
            st, body = await _sup(session, sup_token, method, path, payload, timeout)
        except TunnelError as err:
            _step(trace, f"{method} {path}", False, str(err), tunnel_token)
            raise
        ok = st == 200
        _step(trace, f"{method} {path}", ok, f"HTTP {st} en {int((time.monotonic() - t0) * 1000)} ms" + ("" if ok else f" : {_msg(body, st)}"), tunnel_token)
        return st, body

    st, body = await call("GET", "/addons")
    slug = None
    if st == 200:
        a = _trouver(((body or {}).get("data") or {}).get("addons", []), installes=True)
        slug = a.get("slug") if a else None
    _step(trace, "Add-on Cloudflared déjà installé ?", True, f"oui ({slug})" if slug else "non, installation depuis le dépôt")
    if not slug:
        await call("POST", "/store/repositories", {"repository": ADDON_REPO})   # déjà présent : sans conséquence
        await call("POST", "/store/reload")
        st, body = await call("GET", "/store/addons")
        if st != 200:
            raise TunnelError("depot", f"magasin d'add-ons : {_msg(body, st)}")
        a = _trouver(((body or {}).get("data") or {}).get("addons", []), installes=False)
        if not a:
            _step(trace, "Recherche de Cloudflared dans le magasin", False, "introuvable (dépôt ajouté ? connexion Internet du Supervisor ?)")
            raise TunnelError("depot", "add-on Cloudflared introuvable dans le magasin (dépôt non ajouté ?)")
        slug = str(a["slug"])
        st, body = await call("POST", f"/store/addons/{slug}/install", timeout=900)
        if st != 200:
            raise TunnelError("installation", f"installation de l'add-on : {_msg(body, st)}")
    # Le Supervisor remplace toutes les options d'un coup : on part des options actuelles (valeurs par défaut du schéma, dont
    # additional_hosts, obligatoire) et on n'ajoute que le jeton.
    st, body = await call("GET", f"/addons/{slug}/info")
    opts: dict[str, Any] = {}
    if st == 200 and isinstance(body, dict):
        cur = ((body.get("data") or {}).get("options")) or {}
        opts = dict(cur) if isinstance(cur, dict) else {}
    opts.setdefault("additional_hosts", [])
    opts["tunnel_token"] = tunnel_token
    st, body = await call("POST", f"/addons/{slug}/options", {"options": opts, "boot": "auto"})
    if st != 200:
        raise TunnelError("options", f"réglage de l'add-on : {_msg(body, st)}".replace(tunnel_token, "***"))
    st, body = await call("POST", f"/addons/{slug}/restart", timeout=120)
    if st != 200:
        st, body = await call("POST", f"/addons/{slug}/start", timeout=120)
        if st != 200:
            raise TunnelError("demarrage", f"démarrage de l'add-on : {_msg(body, st)}")
    res: dict[str, Any] = {"addon": slug}
    await asyncio.sleep(SETTLE)
    try:
        st, body = await call("GET", f"/addons/{slug}/info")
        d = (body or {}).get("data") or {} if isinstance(body, dict) else {}
        res.update({"addon_etat": d.get("state"), "addon_version": d.get("version"), "addon_demarrage": d.get("boot")})
    except Exception as err:   # le diagnostic ne doit jamais faire échouer l'installation
        _step(trace, f"GET /addons/{slug}/info", False, str(err))
    try:
        txt = redact(await _sup_text(session, sup_token, f"/addons/{slug}/logs"), tunnel_token)
        res["addon_journal"] = [l for l in txt.splitlines() if l.strip()][-15:]
        _step(trace, f"GET /addons/{slug}/logs", True, f"{len(res['addon_journal'])} lignes")
    except Exception as err:
        _step(trace, f"GET /addons/{slug}/logs", False, str(err))
    return res


def docker_command(tunnel_token: str) -> str:
    """Commande pour une installation Docker (à ne montrer que sur demande explicite : elle contient le jeton)."""
    return f"docker run -d --name cloudflared --restart unless-stopped --network host cloudflare/cloudflared:latest tunnel --no-autoupdate run --token {tunnel_token}"
