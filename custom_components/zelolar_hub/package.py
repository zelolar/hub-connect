"""Package d'installation : téléchargé depuis le hub (jeton de l'installation) et déposé dans /config/zelolar_package/, sans rien activer."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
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


CLES_INSTALLATION = ("installed_sha", "installed_ts", "base_v", "lang_applied", "smoke", "precedent")   # état « installé » à ne pas perdre quand un nouveau package est déposé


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
        return {**{k: v for k, v in current.items() if k in CLES_INSTALLATION}, **res}, "package mis à jour avant l'installation"
    return current, "package déjà à jour"


ADMIN_BLOCK = """    zelolar-admin:
      mode: yaml
      title: ZeloLar Admin
      icon: mdi:shield-account
      show_in_sidebar: true
      require_admin: true
      filename: dashboard_zelolar_admin.yaml
"""
DECLARATION = """
# --- ZeloLar : tableaux de bord (ajouté par zelolar_hub.activer_dashboard) ---
lovelace:
  dashboards:
    zelolar-app:
      mode: yaml
      title: ZeloLar
      icon: zelolar:logo
      show_in_sidebar: true
      filename: dashboard_zelolar.yaml
""" + ADMIN_BLOCK

# Vues réservées à ZeloLar (compte administrateur) : elles vont dans un second tableau de bord « require_admin », jamais visible du client (compte non administrateur).
ADMIN_PATHS = ("parametrage", "reste-a-faire")
ADMIN_FILE = "dashboard_zelolar_admin.yaml"
SHA_FILE = "dashboard_zelolar.sha"   # somme du tableau de bord complet servi par le hub, avec celle du fichier client écrit (les deux fichiers sont issus d'un seul YAML)


def split_dashboard(data: bytes) -> tuple[bytes, bytes | None]:
    """Sépare le YAML du hub : (vues du client, vues d'administration ou None s'il n'y en a pas / s'il ne reste rien pour le client)."""
    import yaml
    doc = yaml.safe_load(data.decode("utf-8"))
    views = doc.get("views") if isinstance(doc, dict) else None
    if not isinstance(views, list):
        return data, None
    adm = [v for v in views if v.get("path") in ADMIN_PATHS]
    cli = [v for v in views if v.get("path") not in ADMIN_PATHS]
    if not adm or not cli:
        return data, None
    def dump(title: str, vs: list) -> bytes:
        return yaml.safe_dump({"title": title, "views": vs}, allow_unicode=True, sort_keys=False, width=100000).encode("utf-8")
    return dump(str(doc.get("title") or "ZeloLar"), cli), dump("ZeloLar Admin", adm)


def _write_atomic(dst: Path, data: bytes) -> None:
    if dst.exists():
        shutil.copy2(dst, dst.with_name(dst.name + ".bak"))
    tmp = dst.with_name(dst.name + ".zl.tmp")
    tmp.write_bytes(data)
    tmp.replace(dst)


def write_dashboards(config_dir: Path, data: bytes, sha: str) -> dict[str, Any]:
    """Écrit le tableau de bord client (+ celui d'administration s'il est déclaré dans configuration.yaml) et mémorise la somme du YAML complet."""
    cfg = config_dir / "configuration.yaml"
    text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
    cli, adm = split_dashboard(data) if ADMIN_FILE in text else (data, None)
    _write_atomic(config_dir / DASHBOARD_FILE, cli)
    if adm is not None:
        _write_atomic(config_dir / ADMIN_FILE, adm)
    (config_dir / SHA_FILE).write_text(json.dumps({"full": sha.lower(), "client": hashlib.sha256(cli).hexdigest()}), encoding="utf-8")
    return {"admin": adm is not None}


def activate_dashboard(config_dir: Path, name: str) -> dict[str, Any]:
    """Copie le tableau de bord du package déposé vers /config et le déclare dans configuration.yaml (client + administration). Jamais appelé automatiquement.

    Prudent : sauvegarde l'ancien fichier (.bak), n'ajoute la déclaration que si configuration.yaml n'a ni « lovelace: » ni référence au fichier,
    sinon la laisse à faire à la main. Un redémarrage de Home Assistant est nécessaire pour voir un tableau de bord nouvellement déclaré."""
    stem = name[:-4] if name.endswith(".zip") else name
    src = config_dir / FOLDER / stem / "config" / "dashboard_zelolar.yaml"
    if not stem or not src.is_file():
        raise PackageError("aucun tableau de bord dans le package déposé : lancer d'abord telecharger_package")
    data = src.read_bytes()
    cfg = config_dir / "configuration.yaml"
    text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
    res: dict[str, Any]
    anchor = "      filename: dashboard_zelolar.yaml\n"
    if "dashboard_zelolar.yaml" in text:
        if ADMIN_FILE in text:
            res = {"declare": True, "redemarrage": False, "note": "déjà déclaré : rechargez le navigateur"}
        elif anchor in text:
            shutil.copy2(cfg, config_dir / "configuration.yaml.zelolar.bak")
            cfg.write_text(text.replace(anchor, anchor + ADMIN_BLOCK, 1), encoding="utf-8")
            res = {"declare": True, "redemarrage": True, "note": "tableau de bord d'administration ajouté : redémarrer Home Assistant"}
        else:
            res = {"declare": False, "redemarrage": False, "note": "bloc « zelolar-app » modifié à la main : ajouter « zelolar-admin » (config/dashboard_zelolar.declaration.yaml)"}
    elif re.search(r"(?m)^lovelace\s*:", text):
        res = {"declare": False, "redemarrage": False,
               "note": "configuration.yaml contient déjà « lovelace: » : ajouter à la main les blocs « zelolar-app » et « zelolar-admin » de config/dashboard_zelolar.declaration.yaml"}
    else:
        if cfg.exists():
            shutil.copy2(cfg, config_dir / "configuration.yaml.zelolar.bak")
        cfg.write_text(text.rstrip("\n") + "\n" + DECLARATION, encoding="utf-8")
        res = {"declare": True, "redemarrage": True, "note": "redémarrer Home Assistant pour voir le tableau de bord ZeloLar"}
    write_dashboards(config_dir, data, hashlib.sha256(data).hexdigest())
    return {"copie": True, **res}


# --- Mise à jour du tableau de bord par le hub (le hub sert le YAML, hub-connect remplace le fichier installé) ---
DASHBOARD_FILE = "dashboard_zelolar.yaml"
MAX_DASHBOARD = 2 * 1024 * 1024   # les tableaux de bord complets (avec styles) dépassent 512 Ko


def dashboard_url(heartbeat_url: str) -> str:
    """Adresse de api/dashboard.php, à côté de api/heartbeat.php."""
    if heartbeat_url.endswith("heartbeat.php"):
        return heartbeat_url[: -len("heartbeat.php")] + "dashboard.php"
    return urljoin(heartbeat_url, "dashboard.php")


def local_dashboard_sha(config_dir: Path) -> str:
    """Somme du tableau de bord installé (vide si le fichier n'existe pas : le tableau de bord n'est pas activé)."""
    f = config_dir / DASHBOARD_FILE
    try:
        if not f.is_file():
            return ""
        own = hashlib.sha256(f.read_bytes()).hexdigest()
        try:
            m = json.loads((config_dir / SHA_FILE).read_text(encoding="utf-8"))
            if m.get("client") == own and m.get("full"):
                return str(m["full"])      # fichier client inchangé depuis notre écriture : somme du YAML complet du hub
        except (OSError, ValueError):
            pass
        return own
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
    if not (config_dir / DASHBOARD_FILE).is_file():
        raise PackageError("tableau de bord ZeloLar non activé sur cette installation : rien à mettre à jour")
    write_dashboards(config_dir, data, sha)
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


def libelle_package(sha8: str, numero: int = 0) -> str:
    """« n°5 · 00c5934b » quand le hub connaît le numéro de cette empreinte, sinon l'empreinte seule."""
    if not sha8:
        return ""
    return f"n°{numero} · {sha8}" if numero and numero > 0 else sha8


def empreinte_differente(a: str, b: str) -> bool:
    """Compare deux libellés « n°5 · 00c5934b » (ou empreintes seules) : seule l'empreinte, après « · », décide."""
    return a.rsplit(" · ", 1)[-1] != b.rsplit(" · ", 1)[-1]


STYLES_DIR = ".zelolar_styles"   # copies locales du tableau de bord de chaque style (le hub les sert en un appel) : le choix du client s'applique sans attendre le hub
STYLES_OK = ("glass", "vintage", "epure", "nature")


def styles_url(heartbeat_url: str) -> str:
    return dashboard_url(heartbeat_url) + "?styles=1"


def read_styles_index(config_dir: Path) -> dict[str, str]:
    """Somme de chaque copie locale ({style: sha256}) ; {} si aucune."""
    try:
        d = json.loads((config_dir / STYLES_DIR / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: str(v).lower() for k, v in d.items() if k in STYLES_OK and isinstance(v, str)} if isinstance(d, dict) else {}


def write_styles_cache(config_dir: Path, styles: dict[str, tuple[bytes, str]]) -> dict[str, str]:
    """Écrit les copies valides (somme et structure vérifiées) ; renvoie l'index écrit."""
    folder = config_dir / STYLES_DIR
    folder.mkdir(parents=True, exist_ok=True)
    index: dict[str, str] = {}
    for key, (data, sha) in styles.items():
        if key not in STYLES_OK or hashlib.sha256(data).hexdigest() != sha.lower():
            continue
        try:
            check_dashboard(data)
        except PackageError:
            continue
        (folder / (key + ".yaml")).write_bytes(data)
        index[key] = sha.lower()
    (folder / "index.json").write_text(json.dumps(index), encoding="utf-8")
    return index


def apply_style_cache(config_dir: Path, key: str) -> dict[str, Any]:
    """Applique la copie locale du style (même vérifications que le tableau de bord du hub). PackageNone s'il n'y a pas de copie."""
    sha = read_styles_index(config_dir).get(key)
    f = config_dir / STYLES_DIR / (key + ".yaml")
    if not sha or not f.is_file():
        raise PackageNone("pas de copie locale de ce style")
    return apply_dashboard(config_dir, f.read_bytes(), sha)


async def async_fetch_styles(session: aiohttp.ClientSession, heartbeat_url: str, token: str) -> dict[str, tuple[bytes, str]]:
    """Télécharge les tableaux de bord de tous les styles : {style: (contenu, somme annoncée)}."""
    try:
        async with session.get(styles_url(heartbeat_url), headers={"Authorization": f"Bearer {token}"}, timeout=aiohttp.ClientTimeout(total=60)) as r:
            if r.status == 404:
                raise PackageNone("aucun tableau de bord pour cette installation")
            if r.status != 200:
                raise PackageError(f"hub : HTTP {r.status}")
            buf = bytearray()
            async for chunk in r.content.iter_chunked(65536):
                buf += chunk
                if len(buf) > 4 * MAX_DASHBOARD + 65536:
                    raise PackageError("réponse trop volumineuse")
            doc = json.loads(bytes(buf).decode("utf-8"))
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise PackageError(f"hub injoignable ({type(err).__name__})") from err
    except ValueError as err:
        raise PackageError("réponse illisible") from err
    out: dict[str, tuple[bytes, str]] = {}
    for k, v in (doc.get("styles") or {}).items() if isinstance(doc, dict) else []:
        if k in STYLES_OK and isinstance(v, dict) and isinstance(v.get("yaml"), str):
            out[k] = (v["yaml"].encode("utf-8"), str(v.get("sha") or ""))
    return out
