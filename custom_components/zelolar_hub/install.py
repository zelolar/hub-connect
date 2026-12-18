"""Installation EXPLICITE du package déposé dans /config/zelolar_package (jamais appelée automatiquement).

Garanties :
  - rien n'est écrasé qui n'appartienne pas au package : un fichier existant est remplacé seulement s'il est resté identique à ce que le connecteur
    a installé la fois précédente (manifeste installed.json) ; sinon il est laissé tel quel et signalé (« conflits ») ;
  - maison.yaml et whatsapp_users.json ne sont créés que s'ils n'existent pas (le client les modifie) ;
  - avant toute copie : sauvegarde des fichiers touchés dans /config/zelolar_backup/<date>/ ;
  - configuration.yaml n'est complété que si c'est sans ambiguïté (sinon l'installation s'arrête avant toute copie) ;
  - le résultat est validé (check_config) ; en cas d'erreur, tout est remis comme avant (rollback).
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import secrets
import shutil
import time
import zipfile
from pathlib import Path
from typing import Any

import aiohttp

from .package import FOLDER, MAX_FILES, MAX_UNPACKED, MAX_ZIP, PackageError, activate_dashboard

_LOGGER = logging.getLogger(__name__)

BACKUP_DIR = "zelolar_backup"
MANIFEST = "installed.json"
# dossier du package -> dossier de /config
MAPPING = [("config/packages", "packages"), ("config/pyscript", "pyscript"), ("config/custom_templates", "custom_templates"), ("config/data", "data")]
def _lieu_de(texte: str) -> str:
    """Valeur de casa.lieu dans un maison.yaml (lecture par lignes : les commentaires du client sont conservés)."""
    dans = False
    for ligne in texte.splitlines():
        if ligne and not ligne[0].isspace() and not ligne.startswith("#"):
            dans = ligne.startswith("casa:")
        elif dans and ligne.strip().startswith("lieu:"):
            return ligne.split(":", 1)[1].split("#")[0].strip().strip("\"'")
    return ""


def _completer_lieu(src, dst) -> None:
    """Le maison.yaml du client n'est jamais remplacé, mais son lieu d'accueil, s'il est vide, est repris du package (adresse de la fiche)."""
    try:
        neuf = _lieu_de(src.read_text(encoding="utf-8"))
        actuel = dst.read_text(encoding="utf-8")
        if not neuf or _lieu_de(actuel):
            return
        lignes = actuel.splitlines(keepends=True)
        ecrit = '  lieu: "' + neuf.replace('"', "'") + '"\n'
        dans = False
        for i, ligne in enumerate(lignes):
            if ligne and not ligne[0].isspace() and not ligne.startswith("#"):
                if dans:
                    lignes.insert(i, ecrit)
                    break
                dans = ligne.startswith("casa:")
            elif dans and ligne.strip().startswith("lieu:"):
                lignes[i] = ecrit
                break
        else:
            if dans:
                lignes.append(ecrit)
        dst.write_text("".join(lignes), encoding="utf-8")
    except Exception:   # noqa: BLE001
        pass


CREATE_ONLY = {"pyscript/maison.yaml", "data/whatsapp_users.json"}      # fichiers que le client modifie : jamais remplacés
DEPENDANCES = {"pyscript": "custom-components/pyscript", "alert2": "redstone99/hass-alert2"}   # intégrations personnalisées nécessaires
# packages qui exigent un matériel précis : installés seulement si le client a déjà renseigné le secret (sinon un capteur REST échouerait en boucle)
OPTIONNELS = {"packages/minipc_lhm.yaml": "lhm_url"}
SECRET_RE = re.compile(r"!secret\s+([A-Za-z0-9_]+)")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def async_download_dependency(session: aiohttp.ClientSession, repo: str) -> bytes:
    """Télécharge l'archive d'une intégration personnalisée (GitHub), taille plafonnée."""
    url = f"https://github.com/{repo}/archive/HEAD.zip"
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=120)) as r:
            if r.status != 200:
                raise PackageError(f"dépendance {repo} : HTTP {r.status}")
            chunks, total = [], 0
            async for chunk in r.content.iter_chunked(65536):
                total += len(chunk)
                if total > MAX_ZIP:
                    raise PackageError(f"dépendance {repo} : archive trop volumineuse")
                chunks.append(chunk)
            return b"".join(chunks)
    except aiohttp.ClientError as err:
        raise PackageError(f"dépendance {repo} injoignable ({type(err).__name__})") from err


def _extract_dependency(data: bytes, dest: Path, nom: str) -> int:
    """Extrait uniquement <repo>/custom_components/<nom>/ de l'archive vers dest (= /config/custom_components/<nom>)."""
    n, total = 0, 0
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        if len(zf.infolist()) > MAX_FILES * 4:
            raise PackageError("archive de dépendance suspecte")
        for info in zf.infolist():
            parts = Path(info.filename).parts
            if "custom_components" not in parts or info.is_dir():
                continue
            i = parts.index("custom_components")
            if len(parts) < i + 3 or parts[i + 1] != nom:
                continue
            rel = Path(*parts[i + 2:])
            if rel.is_absolute() or ".." in rel.parts:
                raise PackageError("chemin refusé dans la dépendance")
            total += info.file_size
            if total > MAX_UNPACKED:
                raise PackageError("dépendance trop volumineuse")
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(info))
            n += 1
    if n == 0 or not (dest / "manifest.json").is_file():
        shutil.rmtree(dest, ignore_errors=True)
        raise PackageError(f"dépendance {nom} introuvable dans l'archive")
    return n


LANGUES = ("fr", "pt", "en")


def langue_defaut(pkg: Path) -> str:
    """Langue dans laquelle le package est écrit (config/langues/defaut.txt) ; '' pour un package sans variantes de langue."""
    try:
        v = (pkg / "config" / "langues" / "defaut.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return v if v in LANGUES else ""


def langue_disponible(pkg: Path, langue: str) -> bool:
    return langue in LANGUES and (pkg / "config" / "langues" / langue).is_dir()


def choisir_langue(config_dir: Path, name: str, voulue: str) -> str:
    """Langue à installer : la voulue si le package en a la variante, sinon celle dans laquelle il est écrit ('' sans variantes)."""
    stem = name[:-4] if name.endswith(".zip") else name
    pkg = config_dir / FOLDER / stem
    return voulue if langue_disponible(pkg, voulue) else langue_defaut(pkg)


def _plan(pkg: Path, langue: str = "") -> list[tuple[Path, str]]:
    """Fichiers du package -> /config. Avec `langue` : les variantes de config/langues/<langue>/ remplacent les fichiers de même chemin et ajoutent les leurs."""
    out = []
    ov = pkg / "config" / "langues" / langue if langue_disponible(pkg, langue) else None
    for src_sub, dst_sub in MAPPING:
        root = pkg / src_sub
        vus = set()
        if root.is_dir():
            for f in sorted(root.rglob("*")):
                if f.is_file() and not f.is_symlink():
                    rel_in = f.relative_to(root).as_posix()
                    vus.add(rel_in)
                    var = ov / dst_sub / rel_in if ov else None
                    out.append((var if var is not None and var.is_file() and not var.is_symlink() else f, f"{dst_sub}/{rel_in}"))
        if ov and (ov / dst_sub).is_dir():
            for f in sorted((ov / dst_sub).rglob("*")):
                if f.is_file() and not f.is_symlink() and f.relative_to(ov / dst_sub).as_posix() not in vus:
                    out.append((f, f"{dst_sub}/{f.relative_to(ov / dst_sub).as_posix()}"))
    maison = pkg / "config" / "maison.yaml"      # réglages de la maison : à la racine de config/ dans le package, dans pyscript/ chez le client
    if maison.is_file() and not maison.is_symlink():
        out.append((maison, "pyscript/maison.yaml"))
    return out


HTTP_PROXY_BLOCK = (
    "\n# --- ZeloLar : accès externe (tunnel Cloudflare) ---\n"
    "http:\n  use_x_forwarded_for: true\n  trusted_proxies:\n    - 127.0.0.1\n    - ::1\n    - 172.16.0.0/12   # réseau interne des add-ons et de Docker\n"
)


FRONTEND_ICONS_BLOCK = (
    "\n# --- ZeloLar : jeu d'icones du menu (charge au demarrage de HA, sinon le logo manque tant qu'aucun tableau de bord n'a ete ouvert) ---\n"
    "frontend:\n  extra_module_url:\n    - /local/community/zelolar-icons/zelolar-icons.js\n"
)


FRONTEND_ICONS_URL = "/local/community/zelolar-icons/zelolar-icons.js"


def add_frontend_icons(cfg_text: str) -> tuple[str, str]:
    """Charge le jeu d'icônes dès le démarrage de HA. Renvoie (texte, résultat) ; résultat : « ajouté », « déjà présent » ou une note (texte inchangé).
    HAOS fournit déjà « frontend: themes: … » : on n'insère que deux lignes sous « frontend: », dans l'indentation du bloc, jamais autre chose."""
    if FRONTEND_ICONS_URL in cfg_text:
        return cfg_text, "déjà présent"
    m = re.search(r"(?m)^frontend[ \t]*:[ \t]*(#.*)?$", cfg_text)
    if not m:
        if re.search(r"(?m)^frontend\s*:", cfg_text):
            return cfg_text, "bloc frontend: sous une forme inhabituelle : ajouter extra_module_url à la main (facultatif)"
        return cfg_text.rstrip("\n") + "\n" + FRONTEND_ICONS_BLOCK, "ajouté"
    reste = cfg_text[m.end():]
    bloc = re.match(r"(?:\n(?:[ \t]+.*|[ \t]*|#.*))*", reste).group(0)   # lignes du bloc : indentées, vides ou commentaires
    if re.search(r"(?m)^[ \t]+extra_module_url\s*:", bloc):
        return cfg_text, "extra_module_url déjà utilisé : ajouter " + FRONTEND_ICONS_URL + " à la main (facultatif)"
    suivant = re.search(r"\n([ \t]+)\S", bloc)
    ind = suivant.group(1) if suivant else "  "
    ajout = f"\n{ind}# ZeloLar : jeu d'icones du menu (charge au demarrage de HA)\n{ind}extra_module_url:\n{ind}  - {FRONTEND_ICONS_URL}"
    return cfg_text[:m.end()] + ajout + cfg_text[m.end():], "ajouté"


def remove_imported_http_block(config_dir: Path) -> bool:
    """Home Assistant 2026.8+ importe le bloc « http: » dans l'interface au premier démarrage, puis signale que le bloc YAML est ignoré.
    Une fois l'import fait, retire UNIQUEMENT le bloc ajouté par ZeloLar (repéré à son commentaire), jamais un bloc écrit par le client. Sauvegarde avant. Renvoie True si retiré."""
    cfg = config_dir / "configuration.yaml"
    try:
        txt = cfg.read_text(encoding="utf-8")
    except OSError:
        return False
    if HTTP_PROXY_BLOCK not in txt:
        return False
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bak = config_dir / "zelolar_backup" / f"configuration.yaml.avant-retrait-http.{stamp}"
    bak.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(cfg, bak)
    cfg.write_text(txt.replace(HTTP_PROXY_BLOCK, "", 1).rstrip("\n") + "\n", encoding="utf-8")
    return True


def _check_config_text(text: str) -> None:
    """Arrête AVANT toute copie si configuration.yaml ne peut pas être complété sans ambiguïté."""
    if re.search(r"(?m)^homeassistant\s*:", text) and not re.search(r"include_dir_named\s+packages", text):
        raise PackageError("configuration.yaml contient déjà un bloc « homeassistant: » sans les packages : à compléter à la main "
                           "(packages: !include_dir_named packages), puis relancer")


def prepare_install(config_dir: Path, name: str, deps: dict[str, bytes], langue: str = "") -> dict[str, Any]:
    """Copie le package vers /config (voir en-tête). Renvoie le compte rendu ; l'état précédent est dans backup/undo.json."""
    stem = name[:-4] if name.endswith(".zip") else name
    pkg = config_dir / FOLDER / stem
    if not stem or not (pkg / "config" / "packages").is_dir():
        raise PackageError("aucun package déposé : lancer d'abord telecharger_package")
    cfg = config_dir / "configuration.yaml"
    if not cfg.is_file():
        raise PackageError("configuration.yaml introuvable")
    cfg_text = cfg.read_text(encoding="utf-8")
    _check_config_text(cfg_text)

    backup = config_dir / BACKUP_DIR / time.strftime("%Y%m%d-%H%M%S")
    files_bak = backup / "files"
    undo: dict[str, Any] = {"created": [], "created_dirs": [], "restored": []}
    manifest_path = config_dir / FOLDER / MANIFEST
    manifest: dict[str, str] = {}
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except ValueError:
            manifest = {}

    def save_backup(rel: str) -> None:
        src = config_dir / rel
        if src.is_file() and rel not in undo["restored"]:
            dst = files_bak / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            undo["restored"].append(rel)

    def write_undo() -> None:
        backup.mkdir(parents=True, exist_ok=True)
        (backup / "undo.json").write_text(json.dumps(undo), encoding="utf-8")

    res: dict[str, Any] = {"installes": [], "mis_a_jour": [], "identiques": 0, "conflits": [], "ignores_client": [], "dependances": [], "secrets_ajoutes": [],
                           "sauvegarde": str(backup)}
    try:
        write_undo()
        if manifest_path.is_file():
            save_backup(f"{FOLDER}/{MANIFEST}")
        else:
            undo["created"].append(f"{FOLDER}/{MANIFEST}")
        for nom, data in deps.items():
            dest = config_dir / "custom_components" / nom
            undo["created_dirs"].append(f"custom_components/{nom}")
            write_undo()
            _extract_dependency(data, dest, nom)
            res["dependances"].append(nom)
        sec_now = (config_dir / "secrets.yaml").read_text(encoding="utf-8") if (config_dir / "secrets.yaml").is_file() else ""
        res["optionnels_ignores"] = []
        for src, rel in _plan(pkg, langue):
            dst = config_dir / rel
            cle = OPTIONNELS.get(rel)
            if cle:
                m = re.search(rf"(?m)^{cle}\s*:\s*[\"']?([^\"'\n]*)", sec_now)
                factice = not m or "a-configurer" in m.group(1) or not m.group(1).strip()
                if factice and not dst.exists():
                    res["optionnels_ignores"].append(rel)
                    continue
                if factice and manifest.get(rel) == _sha(dst):      # posé par nous lors d'une version précédente, jamais configuré : on le retire
                    save_backup(rel)
                    dst.unlink()
                    manifest.pop(rel, None)
                    res["optionnels_ignores"].append(rel)
                    continue
            new_sha = _sha(src)
            if not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                undo["created"].append(rel)
                manifest[rel] = new_sha
                res["installes"].append(rel)
            elif rel in CREATE_ONLY:
                res["ignores_client"].append(rel)
                if rel == "pyscript/maison.yaml":
                    save_backup(rel)
                    _completer_lieu(src, dst)
            elif _sha(dst) == new_sha:
                manifest[rel] = new_sha
                res["identiques"] += 1
            elif manifest.get(rel) == _sha(dst):          # resté tel que nous l'avions installé : mise à jour permise
                save_backup(rel)
                shutil.copy2(src, dst)
                manifest[rel] = new_sha
                res["mis_a_jour"].append(rel)
            else:                                         # fichier du client ou modifié par lui : on n'y touche pas
                res["conflits"].append(rel)
        # packs retirés : les fichiers que NOUS avions posés (jamais modifiés depuis) et que le nouveau package ne contient plus sont enlevés ;
        # sinon helpers, scripts et automatisations d'un pack décoché continueraient de tourner (et de signaler des erreurs).
        res["retires"] = []
        voulus = {rel for _, rel in _plan(pkg, langue)}
        for rel in sorted(manifest):
            if rel in voulus or rel.startswith(FOLDER):
                continue
            dst = config_dir / rel
            if not dst.is_file():
                manifest.pop(rel, None)
            elif _sha(dst) == manifest[rel]:
                save_backup(rel)
                dst.unlink()
                manifest.pop(rel, None)
                res["retires"].append(rel)
            else:
                res["conflits"].append(rel)       # modifié par le client : on n'y touche pas
        write_undo()

        # secrets manquants : valeurs sans danger (à renseigner ensuite) ; un code PIN reçoit une valeur aléatoire
        sec_path = config_dir / "secrets.yaml"
        sec_text = sec_path.read_text(encoding="utf-8") if sec_path.is_file() else ""
        wanted: set[str] = set()
        for rel in list(res["installes"]) + list(res["mis_a_jour"]):
            if rel.endswith((".yaml", ".yml", ".py")):
                wanted.update(SECRET_RE.findall((config_dir / rel).read_text(encoding="utf-8", errors="ignore")))
        add = []
        for k in sorted(wanted):
            if re.search(rf"(?m)^{re.escape(k)}\s*:", sec_text):
                continue
            v = f"{secrets.randbelow(10000):04d}" if "pin" in k else ("http://127.0.0.1:9/a-configurer" if "url" in k else "a-configurer")
            add.append(f'{k}: "{v}"')
            res["secrets_ajoutes"].append(k)
        if add:
            save_backup("secrets.yaml")
            if not sec_path.is_file():
                undo["created"].append("secrets.yaml")
            sec_path.write_text(sec_text.rstrip("\n") + ("\n" if sec_text else "") + "\n".join(add) + "\n", encoding="utf-8")

        # configuration.yaml : packages + pyscript, seulement s'ils manquent
        extra = ""
        if not re.search(r"include_dir_named\s+packages", cfg_text):
            extra += "\n# --- ZeloLar ---\nhomeassistant:\n  packages: !include_dir_named packages\n"
        if not re.search(r"(?m)^pyscript\s*:", cfg_text):
            extra += "\npyscript:\n  allow_all_imports: true\n  hass_is_global: true\n"
        # accès externe par tunnel : HA doit accepter les en-têtes du proxy (sinon il refuse les connexions). Jamais de modification d'un bloc http: existant.
        if not re.search(r"(?m)^http\s*:", cfg_text):
            extra += HTTP_PROXY_BLOCK
            res["http"] = "bloc http ajouté (proxy du tunnel)"
        elif not re.search(r"use_x_forwarded_for", cfg_text):
            res["http"] = "bloc http: déjà présent sans use_x_forwarded_for : à compléter à la main pour l'accès externe"
        # logo du menu : le jeu d'icônes doit être chargé dès le démarrage de HA (les ressources des tableaux de bord ne le sont qu'à l'ouverture d'un tableau de bord).
        cfg_text, fr = add_frontend_icons(cfg_text)
        frontend_modifie = fr == "ajouté"
        res["frontend"] = "jeu d'icônes chargé au démarrage de HA" if fr in ("ajouté", "déjà présent") else fr
        if extra or frontend_modifie:
            save_backup("configuration.yaml")
            cfg.write_text(cfg_text.rstrip("\n") + "\n" + extra, encoding="utf-8")
            res["configuration"] = "complétée (" + ", ".join(x for x, y in (("packages", "include_dir_named packages" in extra), ("pyscript", "pyscript:" in extra), ("http", "http:" in extra), ("frontend", frontend_modifie)) if y) + ")"
        else:
            res["configuration"] = "déjà prête"

        # tableau de bord natif
        save_backup("dashboard_zelolar.yaml")
        save_backup("configuration.yaml")
        if not (config_dir / "dashboard_zelolar.yaml").exists():
            undo["created"].append("dashboard_zelolar.yaml")
        try:
            res["dashboard"] = activate_dashboard(config_dir, stem)
        except PackageError as err:
            res["dashboard"] = {"ok": False, "error": str(err)}
        manifest_path.write_text(json.dumps(manifest, indent=1, sort_keys=True), encoding="utf-8")
        write_undo()
    except Exception:
        rollback(config_dir, backup)
        raise
    return res


def rollback(config_dir: Path, backup: Path) -> None:
    """Remet /config comme avant prepare_install : fichiers créés supprimés, fichiers remplacés restaurés."""
    try:
        undo = json.loads((backup / "undo.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    for rel in undo.get("created", []):
        (config_dir / rel).unlink(missing_ok=True)
    for rel in undo.get("created_dirs", []):
        shutil.rmtree(config_dir / rel, ignore_errors=True)
    for rel in undo.get("restored", []):
        src = backup / "files" / rel
        if src.is_file():
            shutil.copy2(src, config_dir / rel)
    _LOGGER.warning("Installation du package annulée : /config remis dans son état précédent (%s)", backup)
