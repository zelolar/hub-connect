"""Modules d'affichage du tableau de bord ZeloLar : Hub Connect n'en est que le moteur. La liste, les versions et les fichiers viennent du hub (api/modules.php) ;
Hub Connect télécharge, contrôle la somme, dépose dans /config/www/community/<dossier>/ (même emplacement que le Marketplace) et déclare les ressources du tableau de bord.
Changer un module ou sa version se fait sur le hub : jamais de nouvelle version de Hub Connect. Au mieux : une erreur ici ne fait jamais échouer l'installation du package."""
from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import aiohttp

_LOGGER = logging.getLogger(__name__)
MAX_MODULE = 2 * 1024 * 1024
COMMUNITY = "www/community"

def module_path(config_dir: Path, mod: dict[str, str]) -> Path:
    return config_dir / COMMUNITY / mod["dossier"] / mod["fichier"]


def module_url(mod: dict[str, str]) -> str:
    return f"/local/community/{mod['dossier']}/{mod['fichier']}?v={mod['version']}"


def module_present(config_dir: Path, mod: dict[str, str]) -> bool:
    """Déjà en place (fichier intact) : ne rien retélécharger."""
    p = module_path(config_dir, mod)
    return p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == mod["sha256"]


def write_module(config_dir: Path, mod: dict[str, str], data: bytes) -> None:
    if hashlib.sha256(data).hexdigest() != mod["sha256"]:
        raise ValueError(f"{mod['nom']} : somme de contrôle incorrecte, fichier refusé")
    p = module_path(config_dir, mod)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def modules_url(heartbeat_url: str) -> str:
    """Adresse de api/modules.php, à côté de api/heartbeat.php."""
    if heartbeat_url.endswith("heartbeat.php"):
        return heartbeat_url[: -len("heartbeat.php")] + "modules.php"
    return urljoin(heartbeat_url, "modules.php")


def modules_sha(mods: list[dict[str, str]]) -> str:
    """Somme d'ensemble, calculée comme le hub (lignes « nom:sha256 » triées) : sert à savoir si l'installé est à jour."""
    return hashlib.sha256("\n".join(sorted(f"{m['nom']}:{m['sha256']}" for m in mods)).encode()).hexdigest()


def _valide(m: Any) -> bool:
    """Un module annoncé par le hub : noms sûrs (aucun chemin), somme de 64 hexadécimaux."""
    import re
    return (isinstance(m, dict) and re.fullmatch(r"[a-z0-9-]+", str(m.get("nom", ""))) is not None and re.fullmatch(r"[A-Za-z0-9._-]+", str(m.get("dossier", ""))) is not None
            and re.fullmatch(r"[A-Za-z0-9._-]+\.js", str(m.get("fichier", ""))) is not None and re.fullmatch(r"[0-9a-f]{64}", str(m.get("sha256", ""))) is not None
            and re.fullmatch(r"[0-9A-Za-z._-]{1,20}", str(m.get("version", ""))) is not None)


async def async_fetch_manifest(session: aiohttp.ClientSession, heartbeat_url: str, token: str) -> list[dict[str, str]]:
    try:
        async with session.get(modules_url(heartbeat_url) + "?info=1", headers={"Authorization": f"Bearer {token}"}, timeout=aiohttp.ClientTimeout(total=30)) as r:
            if r.status == 404:
                return []
            if r.status != 200:
                raise ValueError(f"hub : HTTP {r.status}")
            data = await r.json(content_type=None)
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise ValueError(f"hub injoignable ({type(err).__name__})") from err
    mods = [m for m in (data.get("modules") if isinstance(data, dict) else None) or [] if _valide(m)]
    return mods[:10]


async def async_fetch_module(session: aiohttp.ClientSession, heartbeat_url: str, token: str, mod: dict[str, str]) -> bytes:
    try:
        async with session.get(modules_url(heartbeat_url) + "?f=" + mod["nom"], headers={"Authorization": f"Bearer {token}"}, timeout=aiohttp.ClientTimeout(total=60)) as r:
            if r.status != 200:
                raise ValueError(f"{mod['nom']} : HTTP {r.status}")
            chunks, total = [], 0
            async for chunk in r.content.iter_chunked(65536):   # read(n) ne rend qu'un morceau : on lit tout le corps, plafonné
                total += len(chunk)
                if total > MAX_MODULE:
                    raise ValueError(f"{mod['nom']} : fichier trop volumineux")
                chunks.append(chunk)
            data = b"".join(chunks)
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise ValueError(f"{mod['nom']} injoignable ({type(err).__name__})") from err
    if len(data) > MAX_MODULE:
        raise ValueError(f"{mod['nom']} : fichier trop volumineux")
    return data


async def async_register_resource(hass: Any, mod: dict[str, str]) -> str:
    """Déclare le module comme ressource du tableau de bord (stockage). Renvoie « déclaré », « déjà déclaré » ou une note."""
    try:
        from homeassistant.components import lovelace  # noqa: PLC0415
        data = hass.data.get(getattr(lovelace, "LOVELACE_DATA", None) or "lovelace")
        res = getattr(data, "resources", None) if not isinstance(data, dict) else data.get("resources")
    except Exception as err:   # noqa: BLE001
        return f"ressource non déclarée ({type(err).__name__})"
    if res is None or not hasattr(res, "async_create_item"):
        return "ressources en YAML : ajouter " + module_url(mod) + " (type module) à la main"
    if not getattr(res, "loaded", True) and hasattr(res, "async_load"):
        await res.async_load()
        res.loaded = True
    for it in res.async_items():
        url = str(it.get("url", ""))
        if url.split("?")[0].endswith("/" + mod["fichier"]):
            if url == module_url(mod) or not url.startswith("/local/community/"):
                return "déjà déclaré"          # même version, ou installé par le Marketplace : on n'y touche pas
            if hasattr(res, "async_update_item") and it.get("id"):
                await res.async_update_item(it["id"], {"res_type": "module", "url": module_url(mod)})   # nouvelle version : change ?v= pour vider le cache du navigateur
                return "mis à jour"
            return "déjà déclaré"
    await res.async_create_item({"res_type": "module", "url": module_url(mod)})
    return "déclaré"


async def async_install_frontend(hass: Any, session: aiohttp.ClientSession, heartbeat_url: str, token: str) -> dict[str, Any]:
    """Installe les modules annoncés par le hub. Renvoie {"modules": {nom: résultat}, "sha": somme d'ensemble installée ("" si tout n'est pas en place)}."""
    cfg = Path(hass.config.config_dir)
    try:
        mods = await async_fetch_manifest(session, heartbeat_url, token)
    except ValueError as err:
        return {"modules": {"hub": f"erreur : {err}"}, "sha": ""}
    out: dict[str, str] = {}
    for mod in mods:
        try:
            if await hass.async_add_executor_job(module_present, cfg, mod):
                etat = "présent"
            else:
                data = await async_fetch_module(session, heartbeat_url, token, mod)
                await hass.async_add_executor_job(write_module, cfg, mod, data)
                etat = "téléchargé"
            out[mod["nom"]] = etat + ", " + await async_register_resource(hass, mod)
        except Exception as err:   # noqa: BLE001
            _LOGGER.warning("Module d'affichage %s : %s", mod["nom"], err)
            out[mod["nom"]] = f"erreur : {err}"
    return {"modules": out, "sha": modules_sha(mods) if mods and frontend_ok(out) else ""}


def frontend_ok(result: dict[str, str]) -> bool:
    return bool(result) and not any(v.startswith("erreur") for v in result.values())
