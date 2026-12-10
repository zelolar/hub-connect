"""Package d'installation : téléchargé depuis le hub (jeton de l'installation) et déposé dans /config/zelolar_package/, sans rien activer."""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import re
import shutil
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urljoin

import aiohttp

_LOGGER = logging.getLogger(__name__)
MAX_ZIP = 20 * 1024 * 1024          # taille maximale du zip
MAX_FILES = 1500
MAX_UNPACKED = 80 * 1024 * 1024     # taille maximale après décompression
FOLDER = "zelolar_package"


class PackageError(Exception):
    """Échec lisible : message affiché dans le résultat du service."""


class PackageNone(PackageError):
    """Le hub n'a aucun package pour cette installation (cas normal des installations existantes) : jamais une erreur pour la vérification automatique."""


def package_url(heartbeat_url: str) -> str:
    """Adresse de api/package.php, à côté de api/heartbeat.php."""
    if heartbeat_url.endswith("heartbeat.php"):
        return heartbeat_url[: -len("heartbeat.php")] + "package.php"
    return urljoin(heartbeat_url, "package.php")


def safe_extract(data: bytes, dest: Path) -> int:
    """Décompresse le zip dans dest en refusant chemins absolus, « .. », liens et zip trop gros. Renvoie le nombre de fichiers."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as err:
        raise PackageError("zip illisible") from err
    infos = zf.infolist()
    if not infos or len(infos) > MAX_FILES:
        raise PackageError("nombre de fichiers invalide")
    if sum(i.file_size for i in infos) > MAX_UNPACKED:
        raise PackageError("package trop volumineux une fois décompressé")
    root = dest.resolve()
    count = 0
    for info in infos:
        name = info.filename
        p = PurePosixPath(name)
        if p.is_absolute() or ".." in p.parts or "\\" in name or ((info.external_attr >> 16) & 0o170000) == 0o120000:
            raise PackageError(f"chemin refusé : {name}")
        target = (root / Path(*p.parts)).resolve()
        if root != target and root not in target.parents:
            raise PackageError(f"chemin refusé : {name}")
        if info.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(zf.read(info))
        count += 1
    return count


def install_files(data: bytes, base: Path, name: str) -> tuple[Path, int]:
    """Dépose le package dans base/<nom sans .zip> (remplace l'ancien dépôt du même nom), jamais ailleurs."""
    stem = name[:-4] if name.endswith(".zip") else name
    if not stem or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_+-" for c in stem):
        raise PackageError("nom de package invalide")
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / f".{stem}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        n = safe_extract(data, tmp)
        final = base / stem
        shutil.rmtree(final, ignore_errors=True)
        tmp.rename(final)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return final, n


async def async_fetch_package(hass, session: aiohttp.ClientSession, heartbeat_url: str, token: str, known_sha: str = "") -> dict[str, Any] | None:
    """Télécharge et dépose le package de cette installation. Ne l'active jamais : l'installateur relit CHECKLIST.md puis copie à la main."""
    url = package_url(heartbeat_url)
    headers = {"Authorization": f"Bearer {token}"}
    try:
        async with session.get(url, params={"info": "1"}, headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as r:
            try:
                info = await r.json(content_type=None) if r.status in (200, 404) else {}
            except (ValueError, aiohttp.ClientError):
                info = {}
            if r.status == 404 and isinstance(info, dict) and info.get("none"):
                raise PackageNone(str(info.get("error") or "aucun package pour cette installation"))
            if r.status != 200 or not isinstance(info, dict) or not info.get("ok"):
                msg = info.get("error") if isinstance(info, dict) else None
                raise PackageError(msg or f"hub : HTTP {r.status}")
        if known_sha and str(info.get("sha256", "")).lower() == known_sha.lower():
            return None   # déjà déposé : rien à faire
        if int(info.get("size", 0)) > MAX_ZIP:
            raise PackageError("package trop volumineux")
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=120)) as r:
            if r.status != 200:
                raise PackageError(f"téléchargement refusé : HTTP {r.status}")
            chunks, total = [], 0
            async for chunk in r.content.iter_chunked(65536):   # read(n) ne rend qu'un morceau : on lit tout le corps, plafonné
                total += len(chunk)
                if total > MAX_ZIP:
                    raise PackageError("package trop volumineux")
                chunks.append(chunk)
            data = b"".join(chunks)
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise PackageError(f"hub injoignable ({type(err).__name__})") from err
    if len(data) > MAX_ZIP:
        raise PackageError("package trop volumineux")
    sha = hashlib.sha256(data).hexdigest()
    if sha != str(info.get("sha256", "")).lower():
        raise PackageError("somme de contrôle différente : package refusé")
    name = str(info.get("name", ""))
    final, count = await hass.async_add_executor_job(install_files, data, Path(hass.config.path(FOLDER)), name)
    result = {"name": name, "sha256": sha, "files": count, "path": str(final), "ts": int(time.time()), "modules": list(info.get("modules") or [])}
    _LOGGER.info("Package %s déposé dans %s (%d fichiers), rien n'est activé", name, final, count)
    return result


async def async_refresh_package(hass, session: aiohttp.ClientSession, heartbeat_url: str, token: str, current: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Avant d'installer : dépose la dernière version du package si le hub en propose une plus récente. Ne fait jamais échouer l'installation :
    hub injoignable ou aucun package -> on garde ce qui est déjà déposé. Renvoie (package à retenir, note)."""
    try:
        res = await async_fetch_package(hass, session, heartbeat_url, token, str(current.get("sha256", "")))
    except PackageNone:
        return current, "aucun package pour cette installation"
    except PackageError as err:
        return current, f"dernière version non récupérée ({err}) : package déjà déposé utilisé"
    if res:
        return res, "package mis à jour avant l'installation"
    return current, "package déjà à jour"


DECLARATION = """
# --- ZeloLar : tableau de bord (ajouté par zelolar_hub.activer_dashboard) ---
lovelace:
  dashboards:
    zelolar-app:
      mode: yaml
      title: ZeloLar
      icon: zelolar:logo
      show_in_sidebar: true
      filename: dashboard_zelolar.yaml
"""


def activate_dashboard(config_dir: Path, name: str) -> dict[str, Any]:
    """Copie le tableau de bord du package déposé vers /config et le déclare dans configuration.yaml. Jamais appelé automatiquement.

    Prudent : sauvegarde l'ancien fichier (.bak), n'ajoute la déclaration que si configuration.yaml n'a ni « lovelace: » ni référence au fichier,
    sinon la laisse à faire à la main. Un redémarrage de Home Assistant est nécessaire pour voir le tableau de bord."""
    stem = name[:-4] if name.endswith(".zip") else name
    src = config_dir / FOLDER / stem / "config" / "dashboard_zelolar.yaml"
    if not stem or not src.is_file():
        raise PackageError("aucun tableau de bord dans le package déposé : lancer d'abord telecharger_package")
    dst = config_dir / "dashboard_zelolar.yaml"
    if dst.exists():
        shutil.copy2(dst, config_dir / "dashboard_zelolar.yaml.bak")
    shutil.copy2(src, dst)
    cfg = config_dir / "configuration.yaml"
    text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
    if "dashboard_zelolar.yaml" in text:
        return {"copie": True, "declare": True, "redemarrage": False, "note": "déjà déclaré : rechargez le navigateur"}
    if re.search(r"(?m)^lovelace\s*:", text):
        return {"copie": True, "declare": False, "redemarrage": False,
                "note": "configuration.yaml contient déjà « lovelace: » : ajouter à la main le bloc « zelolar-app » de config/dashboard_zelolar.declaration.yaml"}
    if cfg.exists():
        shutil.copy2(cfg, config_dir / "configuration.yaml.zelolar.bak")
    cfg.write_text(text.rstrip("\n") + "\n" + DECLARATION, encoding="utf-8")
    return {"copie": True, "declare": True, "redemarrage": True, "note": "redémarrer Home Assistant pour voir le tableau de bord ZeloLar"}


# --- Mise à jour du tableau de bord par le hub (le hub sert le YAML, hub-connect remplace le fichier installé) ---
DASHBOARD_FILE = "dashboard_zelolar.yaml"
MAX_DASHBOARD = 512 * 1024


def dashboard_url(heartbeat_url: str) -> str:
    """Adresse de api/dashboard.php, à côté de api/heartbeat.php."""
    if heartbeat_url.endswith("heartbeat.php"):
        return heartbeat_url[: -len("heartbeat.php")] + "dashboard.php"
    return urljoin(heartbeat_url, "dashboard.php")


def local_dashboard_sha(config_dir: Path) -> str:
    """Somme du tableau de bord installé (vide si le fichier n'existe pas : le tableau de bord n'est pas activé)."""
    f = config_dir / DASHBOARD_FILE
    try:
        return hashlib.sha256(f.read_bytes()).hexdigest() if f.is_file() else ""
    except OSError:
        return ""


def check_dashboard(data: bytes) -> None:
    """Refuse tout ce qui n'est pas un tableau de bord Lovelace lisible (jamais d'écrasement par un fichier invalide)."""
    import yaml
    if not data or len(data) > MAX_DASHBOARD:
        raise PackageError("tableau de bord vide ou trop volumineux : refusé")
    try:
        doc = yaml.safe_load(data.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as err:
        raise PackageError(f"tableau de bord illisible : {type(err).__name__}") from err
    views = doc.get("views") if isinstance(doc, dict) else None
    if not isinstance(views, list) or not views or not all(isinstance(v, dict) for v in views):
        raise PackageError("tableau de bord sans vues : refusé")


def apply_dashboard(config_dir: Path, data: bytes, sha: str) -> dict[str, Any]:
    """Remplace dashboard_zelolar.yaml (ancien fichier gardé en .bak). Ne fait rien si le tableau de bord n'est pas activé chez le client."""
    if hashlib.sha256(data).hexdigest() != sha.lower():
        raise PackageError("somme de contrôle différente : tableau de bord refusé")
    check_dashboard(data)
    dst = config_dir / DASHBOARD_FILE
    if not dst.is_file():
        raise PackageError("tableau de bord ZeloLar non activé sur cette installation : rien à mettre à jour")
    shutil.copy2(dst, config_dir / (DASHBOARD_FILE + ".bak"))
    tmp = config_dir / (DASHBOARD_FILE + ".zl.tmp")
    tmp.write_bytes(data)
    tmp.replace(dst)
    return {"ok": True, "sha256": sha.lower(), "note": "tableau de bord mis à jour : recharger la page du navigateur (menu ⋮ > Rafraîchir)"}


async def async_fetch_dashboard(session: aiohttp.ClientSession, heartbeat_url: str, token: str) -> tuple[bytes, str]:
    """Télécharge le tableau de bord servi par le hub ; renvoie (contenu, somme annoncée). Ne l'applique pas."""
    try:
        async with session.get(dashboard_url(heartbeat_url), headers={"Authorization": f"Bearer {token}"}, timeout=aiohttp.ClientTimeout(total=30)) as r:
            if r.status == 404:
                raise PackageNone("aucun tableau de bord pour cette installation")
            if r.status != 200:
                raise PackageError(f"hub : HTTP {r.status}")
            buf = bytearray()
            async for chunk in r.content.iter_chunked(65536):   # read(n) ne rend qu'un morceau : on lit tout le corps, plafonné
                buf += chunk
                if len(buf) > MAX_DASHBOARD:
                    break
            data = bytes(buf)
            return data, str(r.headers.get("X-Dashboard-Sha256", ""))
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise PackageError(f"hub injoignable ({type(err).__name__})") from err
