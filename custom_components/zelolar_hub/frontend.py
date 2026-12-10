"""Modules d'affichage du tableau de bord ZeloLar (card-mod, button-card, weather-chart-card) : téléchargés depuis GitHub, version et somme figées,
déposés dans /config/www/community/<nom>/ (même emplacement que le Marketplace) et déclarés comme ressources du tableau de bord.
Au mieux : une erreur ici ne fait jamais échouer l'installation du package."""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)
MAX_MODULE = 2 * 1024 * 1024
FRONT_V = 1          # à incrémenter quand la liste ou une version change : refait l'installation au démarrage suivant
COMMUNITY = "www/community"

MODULES: list[dict[str, str]] = [
    {"nom": "card-mod", "dossier": "lovelace-card-mod", "fichier": "card-mod.js", "version": "4.2.1",
     "url": "https://raw.githubusercontent.com/thomasloven/lovelace-card-mod/v4.2.1/card-mod.js",
     "sha256": "5e7e71ad61796f59070f8c4621e69fa8e71a9864d0be0922bc4dbc72f990cd35"},
    {"nom": "button-card", "dossier": "button-card", "fichier": "button-card.js", "version": "7.1.1",
     "url": "https://github.com/custom-cards/button-card/releases/download/v7.1.1/button-card.js",
     "sha256": "c0a6266473621edb052170eb4a8793f634c568115e7ec0f9e928a64d3f290521"},
    {"nom": "weather-chart-card", "dossier": "weather-chart-card", "fichier": "weather-chart-card.js", "version": "2.4.11",
     "url": "https://raw.githubusercontent.com/mlamberts78/weather-chart-card/V2.4.11/dist/weather-chart-card.js",
     "sha256": "5e6324144cf683d54e2c3b3801a48713dd0087b0cf035beebf69d0e2120cee92"},
]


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


async def async_fetch_module(session: aiohttp.ClientSession, mod: dict[str, str]) -> bytes:
    try:
        async with session.get(mod["url"], timeout=aiohttp.ClientTimeout(total=60)) as r:
            if r.status != 200:
                raise ValueError(f"{mod['nom']} : HTTP {r.status}")
            data = await r.content.read(MAX_MODULE + 1)
    except aiohttp.ClientError as err:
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


async def async_install_frontend(hass: Any, session: aiohttp.ClientSession) -> dict[str, str]:
    """Installe les trois modules. Renvoie {nom: résultat}. Un module en échec n'empêche pas les autres."""
    cfg = Path(hass.config.config_dir)
    out: dict[str, str] = {}
    for mod in MODULES:
        try:
            if await hass.async_add_executor_job(module_present, cfg, mod):
                etat = "présent"
            else:
                data = await async_fetch_module(session, mod)
                await hass.async_add_executor_job(write_module, cfg, mod, data)
                etat = "téléchargé"
            out[mod["nom"]] = etat + ", " + await async_register_resource(hass, mod)
        except Exception as err:   # noqa: BLE001
            _LOGGER.warning("Module d'affichage %s : %s", mod["nom"], err)
            out[mod["nom"]] = f"erreur : {err}"
    return out


def frontend_ok(result: dict[str, str]) -> bool:
    return bool(result) and not any(v.startswith("erreur") for v in result.values())
