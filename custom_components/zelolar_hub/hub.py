"""Moteur : envoie l'état au hub toutes les 5 minutes et exécute ses ordres de mise à jour (liste blanche)."""
from __future__ import annotations

import datetime

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from datetime import timedelta
from typing import Any

import aiohttp
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store

from .const import (POLL_INTERVAL, CONF_BACKUP, CONF_MAPPING, CONF_NAME_IGNORE, CONF_PROFILE, CONF_TOKEN, CONF_URL, MAX_COMMANDS,
                    RESULT_SETTLE, MAJ_ATTENTE, SEND_INTERVAL, SIGNAL_UPDATE, SMOKE_DELAY, START_DELAY, DOMAIN, CONNECTOR_VERSION)
from .frontend import async_install_frontend
from .install import DEPENDANCES, LANGUES, async_download_dependency, choisir_langue, langue_disponible, prepare_install, remove_imported_http_block, rollback, BACKUP_DIR
from .package import (CLES_INSTALLATION, FOLDER, libelle_package, async_refresh_package, PackageError, PackageNone, activate_dashboard, apply_dashboard, async_fetch_dashboard, async_fetch_package,
                      local_dashboard_sha, async_fetch_styles, write_styles_cache, read_styles_index, apply_style_cache)
from .payload import build_payload, repair_titles

_LOGGER = logging.getLogger(__name__)

# Nom de chaque langue cible, écrit dans la langue du message affiché (CIBLES[langue du message][langue cible]).
CIBLES = {
    "fr": {"fr": "français", "pt": "portugais (Brésil)", "en": "anglais"},
    "pt": {"fr": "francês", "pt": "português (Brasil)", "en": "inglês"},
    "en": {"fr": "French", "pt": "Portuguese (Brazil)", "en": "English"},
}
BASE_V = 4   # version de la liste des intégrations de base (System Monitor, Uptime, Ping, Speedtest, DNS IP pour l'IP publique, Met.no pour la météo)
_UPDATE_ID = re.compile(r"^update\.[a-z0-9_]{1,80}$")
_ACCESS_LOGIN = re.compile(r"^zl-[a-f0-9]{6,12}$")   # comptes temporaires créés par le hub : rien d'autre n'est jamais supprimé
MAX_ACCESS_TTL = 7200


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


STYLES_DASH = ("glass", "vintage", "epure", "nature")   # ordre des options de input_select.zelolar_style (HA-Socle, package apparence)
STYLE_ENTITY = "input_select.zelolar_style"
LANGUE_CONFIRMER = "input_button.zelolar_langue_confirmer"
LANGUE_ANNULER = "input_button.zelolar_langue_annuler"
LANGUE_ENTITY = "input_select.zelolar_langue"   # options dans l'ordre fr, pt, en (HA-Socle, package apparence)
DELAI_LANGUE_LOCAL = 120   # secondes pendant lesquelles la réponse du hub ne ramène pas le sélecteur en arrière après un choix du client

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
        self.grants: dict[str, dict[str, Any]] = {}   # login -> {user_id, expires}
        self.orders_enabled = False
        self.package: dict[str, Any] = {}      # dernier package déposé (nom, somme, date)
        self.dash_hub = ""                      # somme du tableau de bord que le hub sert (réponse du heartbeat)
        self.dsh_hub: dict[str, str] = {}       # somme du tableau de bord de chaque style côté hub : copies locales tenues à jour
        self._styles_busy = False
        self.lang_hub = ""                       # langue que le hub sert à cette installation (réponse du heartbeat)
        self._lg_local_ts = 0.0                 # dernier choix de langue fait dans HA
        self._lang_lock = asyncio.Lock()
        self._style_lock = asyncio.Lock()
        self.dash_local = ""                    # somme du tableau de bord installé (vide : pas activé)
        self.pkg_nos: dict[str, int] = {}        # empreinte(8) -> n° lisible de l'installation (réponse du heartbeat)
        self.pkg_next = 0                        # n° du package que le hub sert actuellement
        self.pkg_hub = ""                       # somme du package que le hub choisit pour cette installation (réponse du heartbeat)
        self.pkg_name_hub = ""                  # nom de ce package (ex. CH__confort+seguranca.zip)
        self.mods_hub = ""                      # somme des modules d'affichage que le hub sert (réponse du heartbeat)
        self.mods_local = ""                    # somme de ceux que Hub Connect a installés (mémorisée avec le package)
        self.mods_result: dict[str, Any] = {}   # dernier résultat d'installation des modules (sans secret)
        self.dash_result: dict[str, Any] = {}   # dernier résultat de mise à jour du tableau de bord (sans secret)
        self._dash_busy = False
        self.tunnel_ready = False              # le hub a un tunnel prêt pour cette installation (réponse du heartbeat)
        self._sauvegarde_verifiee = False      # état de la copie distante réappliqué une fois depuis ce démarrage
        self._cle_envoyee = False              # la clé de chiffrement des sauvegardes a été remise au hub (depuis ce démarrage)
        self.save_hub = False                  # option « Sauvegarde ZeloLar » cochée dans la fiche du hub : copie distante des sauvegardes de HA
        self.last: dict[str, Any] = {"state": "en attente", "error": None, "ts": None, "commands": []}
        self.install: dict[str, Any] = {"state": "inactif", "detail": None, "ts": None}   # avancement de l'installation du package
        self._unsubs: list = []

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.orders_enabled = bool(data.get("orders", False))
        self.results = list(data.get("results", []))[-3:]
        self.package = data.get("package") if isinstance(data.get("package"), dict) else {}
        self.mods_local = str(data.get("mods") or "")
        self.save_hub = bool(data.get("save_hub", False))
        self.grants = {k: v for k, v in (data.get("grants") or {}).items() if _ACCESS_LOGIN.match(k) and isinstance(v, dict)}
        # Au démarrage de HA : nouvelle heure de démarrage. Après un simple rechargement : on garde l'ancienne.
        if self.hass.state == CoreState.running and data.get("boot"):
            self.boot_ts = float(data["boot"])
        else:
            self.boot_ts = time.time()
            await self._save()

    async def _save(self) -> None:
        await self._store.async_save({"boot": self.boot_ts, "orders": self.orders_enabled, "results": self.results[-3:], "grants": self.grants, "package": self.package, "mods": self.mods_local, "save_hub": self.save_hub})

    async def async_set_orders(self, enabled: bool) -> None:
        self.orders_enabled = enabled
        await self._save()
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    async def async_fetch_package(self) -> dict[str, Any]:
        """Service « telecharger_package » : récupère le package choisi par le hub d'après les packs achetés. N'active rien."""
        try:
            self.package = await async_fetch_package(self.hass, async_get_clientsession(self.hass), self.entry.data[CONF_URL], self.entry.data[CONF_TOKEN])
            out = {"ok": True, **self.package}
        except PackageError as err:
            out = {"ok": False, "error": str(err)}
            self.package = {**self.package, "error": str(err), "error_ts": int(time.time())}
        await self._save()
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)
        return out

    async def async_install_tunnel(self, show_command: bool = False) -> dict[str, Any]:
        """Service « installer_tunnel » : récupère le jeton du tunnel auprès du hub puis installe l'add-on Cloudflared (HA OS). Le jeton n'est jamais renvoyé, sauf commande Docker demandée.
        La réponse contient toujours `diagnostic` (environnement) et `trace` (chaque étape, sans secret) : à copier telle quelle en cas de problème."""
        from .tunnel import TunnelError, _step, async_fetch_tunnel, async_install_addon, async_report_port, docker_command, supervisor_token
        session = async_get_clientsession(self.hass)
        trace: list[str] = []
        port = int(getattr(getattr(self.hass, "http", None), "server_port", None) or 8123)   # 80 sur une HA OS neuve depuis 2026.8
        diag = await self._tunnel_diagnostic(supervisor_token() != "")
        diag["port_ha"] = port
        try:
            t = await async_fetch_tunnel(session, self.entry.data[CONF_URL], self.entry.data[CONF_TOKEN], trace)
            if not supervisor_token():
                _step(trace, "Supervisor", False, "absent : pas d'add-ons")
                out: dict[str, Any] = {"ok": False, "etape": "supervisor", "error": "pas de Supervisor (HA Container) : pas d'add-ons, lancer cloudflared comme conteneur", "host": t["host"], "url": t["url"], "diagnostic": diag, "trace": trace}
                if show_command:
                    out["commande_docker"] = docker_command(t["token"])
                return out
            diag["tunnel_vers"] = await async_report_port(session, self.entry.data[CONF_URL], self.entry.data[CONF_TOKEN], port, trace)
            res = await async_install_addon(session, supervisor_token(), t["token"], trace)
            return {"ok": True, "host": t["host"], "url": t["url"], **res, "diagnostic": diag, "trace": trace}
        except TunnelError as err:
            _LOGGER.warning("Accès externe : %s (étape %s)", err, err.etape)
            return {"ok": False, "etape": err.etape, "error": str(err), "diagnostic": diag, "trace": trace}

    async def _tunnel_diagnostic(self, supervisor: bool) -> dict[str, Any]:
        """Environnement utile au diagnostic de l'accès externe (lecture seule, sans secret)."""
        cfg = Path(self.hass.config.config_dir) / "configuration.yaml"

        def lire() -> dict[str, Any]:
            try:
                txt = cfg.read_text(encoding="utf-8")
            except OSError as err:
                return {"configuration_yaml": f"illisible ({type(err).__name__})"}
            http = re.search(r"^http:\s*$", txt, re.M) is not None
            return {"bloc_http": http, "use_x_forwarded_for": http and "use_x_forwarded_for" in txt, "trusted_proxies": http and "trusted_proxies" in txt}

        d: dict[str, Any] = {"supervisor": supervisor, "hub_connect": CONNECTOR_VERSION, "ha": HA_VERSION, "hub": self.entry.data[CONF_URL]}
        d.update(await self.hass.async_add_executor_job(lire))
        return d

    @property
    def dashboard_outdated(self) -> bool:
        """Le hub sert un tableau de bord différent de celui installé (et celui-ci est activé)."""
        return bool(self.dash_hub and self.dash_local and self.dash_hub != self.dash_local)

    @property
    def package_installed_version(self) -> str:
        sha = str(self.package.get("installed_sha") or "")[:8]
        n = int(self.pkg_nos.get(sha, 0) or 0)
        if not n and sha and sha == self.pkg_hub[:8]:
            n = int(self.pkg_next or 0)   # installé depuis HA (sans ordre du hub) mais c'est celui que le hub sert : même numéro
        return libelle_package(sha, n)

    @property
    def package_latest_version(self) -> str:
        return libelle_package(self.pkg_hub[:8], int(self.pkg_next or 0))

    def _dash_failed_recently(self) -> bool:
        r = self.dash_result
        return bool(r and not r.get("ok") and r.get("hub_sha") == self.dash_hub and time.time() - float(r.get("ts") or 0) < 3600)

    async def async_update_dashboard(self, auto: bool = False) -> dict[str, Any]:
        """Service « mettre_a_jour_dashboard » : télécharge le tableau de bord servi par le hub et remplace dashboard_zelolar.yaml (ancien gardé en .bak).
        N'agit que si le tableau de bord ZeloLar est déjà activé ; un fichier invalide ou à somme différente est refusé."""
        if self._dash_busy:
            return {"ok": False, "error": "mise à jour déjà en cours"}
        self._dash_busy = True
        try:
            data, sha = await async_fetch_dashboard(async_get_clientsession(self.hass), self.entry.data[CONF_URL], self.entry.data[CONF_TOKEN])
            res = await self.hass.async_add_executor_job(apply_dashboard, Path(self.hass.config.config_dir), data, sha)
            self.dash_local = res["sha256"]
            out = {**res, "auto": auto, "ts": int(time.time()), "hub_sha": self.dash_hub}
            _LOGGER.info("Tableau de bord ZeloLar mis à jour (%s)", "automatique" if auto else "manuel")
        except (PackageError, PackageNone, OSError) as err:
            out = {"ok": False, "error": str(err), "auto": auto, "ts": int(time.time()), "hub_sha": self.dash_hub}
            _LOGGER.warning("Mise à jour du tableau de bord impossible : %s", err)
        finally:
            self._dash_busy = False
        self.dash_result = out
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)
        return out

    async def async_activate_dashboard(self) -> dict[str, Any]:
        """Service « activer_dashboard » : à lancer explicitement après telecharger_package. Ne touche rien d'autre."""
        try:
            res = await self.hass.async_add_executor_job(activate_dashboard, Path(self.hass.config.config_dir), str(self.package.get("name", "")))
            return {"ok": True, **res}
        except (PackageError, OSError) as err:
            return {"ok": False, "error": str(err)}

    def _set_install(self, state: str, detail: str | None = None) -> None:
        """Avancement visible dans Home Assistant (capteur « Installation du package »)."""
        self.install = {"state": state, "detail": detail, "ts": int(time.time())}
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    async def async_install_package(self, restart: bool = False) -> dict[str, Any]:
        """Enveloppe : suit l'avancement, quel que soit le résultat."""
        if self.install["state"] == "en cours":
            return {"ok": False, "error": "une installation est déjà en cours"}
        self._set_install("en cours", "récupération de la dernière version du package")
        try:
            self.package, note_pkg = await async_refresh_package(self.hass, async_get_clientsession(self.hass), self.entry.data[CONF_URL], self.entry.data[CONF_TOKEN], self.package)
            await self._save()
            self._set_install("en cours", "sauvegarde et copie des fichiers")
            res = await self._install_package(restart)
            res["package"] = note_pkg
        except Exception as err:   # noqa: BLE001
            self._set_install("erreur", f"{type(err).__name__}: {err}")
            raise
        if res.get("ok"):
            self._set_install("redémarrage en cours" if restart else "installé : redémarrer HA", res.get("note"))
        else:
            self._set_install("annulé" if res.get("annule") else "erreur", " | ".join([str(res.get("error"))] + [str(d) for d in (res.get("details") or [])[:5]]))
        return res

    async def _install_package(self, restart: bool = False, langue: str | None = None) -> dict[str, Any]:
        """Service « installer_package » : copie le package déposé dans /config (voir install.py), valide la configuration, annule si elle est invalide.
        Uniquement sur appel explicite ; sans package déposé (installations existantes) : refus, rien n'est touché."""
        name = str(self.package.get("name", ""))
        if not name or self.package.get("error") and not self.package.get("sha256"):
            return {"ok": False, "error": "aucun package pour cette installation : rien à installer"}
        cfg_dir = Path(self.hass.config.config_dir)
        session = async_get_clientsession(self.hass)
        try:
            deps = {}
            for nom, repo in DEPENDANCES.items():
                if not (cfg_dir / "custom_components" / nom).is_dir():
                    deps[nom] = await async_download_dependency(session, repo)
            lg = await self.hass.async_add_executor_job(choisir_langue, cfg_dir, name, langue if langue is not None else self._langue_voulue())
            res = await self.hass.async_add_executor_job(prepare_install, cfg_dir, name, deps, lg)
        except (PackageError, OSError) as err:
            return {"ok": False, "error": str(err)}
        self._set_install("en cours", "validation de la configuration")
        errors = await self._check_config(bool(deps))
        if errors:
            _LOGGER.warning("Configuration invalide après installation du package : %s", " | ".join(errors[:10]))
            await self.hass.async_add_executor_job(rollback, cfg_dir, Path(res["sauvegarde"]))
            return {"ok": False, "annule": True, "error": "configuration invalide : installation annulée, /config remis comme avant", "details": errors[:10]}
        res["integrations"] = await self.async_integrations_base()
        res["modules"] = await self._modules_affichage()
        res["tableau_defaut"] = await self._definir_tableau_defaut()
        res["sauvegarde_auto"] = await self._definir_sauvegarde_auto()
        res["redemarrage"] = bool(restart)
        res["ok"] = True
        precedent = None
        if self.package.get("installed_sha"):   # ce qui était installé avant : le retour arrière le remet (avec la sauvegarde de /config faite juste avant)
            precedent = {"sha": self.package.get("installed_sha"), "ts": self.package.get("installed_ts"), "lang": self.package.get("lang_applied"),
                         "base_v": self.package.get("base_v"), "sauvegarde": res.get("sauvegarde")}
        self.package = {**self.package, "installed_ts": int(time.time()), "installed_sha": str(self.package.get("sha256", "")).lower(), "lang_applied": lg, "precedent": precedent}
        await self._save()
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)
        if restart:
            await self.hass.services.async_call("homeassistant", "restart", blocking=False)
        else:
            res["note"] = "redémarrer Home Assistant pour activer le package"
        return res

    async def async_revert_package(self, restart: bool = False) -> dict[str, Any]:
        """Retour à la version précédente du package : remet /config comme avant la DERNIÈRE installation (fichiers créés retirés, fichiers remplacés restaurés,
        depuis la sauvegarde faite à ce moment-là). Une seule étape en arrière ; sans installation précédente ou sans sauvegarde : refus, rien n'est touché."""
        if self.install["state"] == "en cours":
            return {"ok": False, "error": "une installation est déjà en cours"}
        prec = self.package.get("precedent")
        if not isinstance(prec, dict) or not prec.get("sauvegarde"):
            return {"ok": False, "error": "pas de version précédente à restaurer (une seule étape en arrière, après une mise à jour du package)"}
        backup = Path(str(prec["sauvegarde"]))
        cfg_dir = Path(self.hass.config.config_dir)
        if backup.parent != cfg_dir / BACKUP_DIR or not (backup / "undo.json").is_file():
            return {"ok": False, "error": "la sauvegarde de la version précédente est introuvable"}
        self._set_install("en cours", "retour à la version précédente du package")
        try:
            await self.hass.async_add_executor_job(rollback, cfg_dir, backup)
            await self.hass.async_add_executor_job(backup.rename, backup.with_name(backup.name + ".annule"))
        except OSError as err:
            self._set_install("erreur", f"retour arrière : {err}")
            return {"ok": False, "error": str(err)}
        self.package = {**self.package, "installed_sha": prec.get("sha") or "", "installed_ts": prec.get("ts") or 0, "lang_applied": prec.get("lang") or "",
                        "base_v": prec.get("base_v") or self.package.get("base_v"), "precedent": None}
        await self._save()
        self._set_install("redémarrage en cours" if restart else "ok", "version précédente du package restaurée")
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)
        if restart:
            await self.hass.services.async_call("homeassistant", "restart", blocking=False)
        return {"ok": True, "restaure": prec.get("sha"), "redemarrage": bool(restart)}

    async def _definir_tableau_defaut(self) -> bool:
        """Tableau de bord ZeloLar = tableau de bord par défaut du système (HA 2025.12+ : Paramètres > Tableaux de bord). Uniquement à l'installation d'un package
        (jamais sur les installations existantes) et seulement si aucun défaut n'a été choisi ; un choix existant (ou celui d'un utilisateur) n'est pas écrasé."""
        try:
            from homeassistant.components.frontend.storage import async_system_store
            store = await async_system_store(self.hass)
            core = dict((getattr(store, "data", None) or {}).get("core") or {})
            if core.get("default_panel") not in (None, "", "lovelace", "home"):
                return False
            core["default_panel"] = "zelolar-app"
            await store.async_set_item("core", core)
            return True
        except Exception as err:   # noqa: BLE001 : HA plus ancien ou structure changée : sans conséquence
            _LOGGER.info("Tableau de bord par défaut non défini : %s", err)
            return False

    async def _changer_sauvegarde_hub(self, actif: bool) -> None:
        """L'option « Sauvegarde ZeloLar » a changé dans la fiche : l'agent apparaît ou disparaît, la planification de HA suit."""
        self.save_hub = actif
        await self._save()
        try:
            from .backup import agent_id, notify_listeners
            notify_listeners(self.hass)
            if actif:
                _LOGGER.info("Sauvegarde automatique ZeloLar : %s", await self._definir_sauvegarde_auto())   # client inscrit à la sauvegarde ZeloLar : la sauvegarde native doit tourner aussi (sans écraser un réglage existant)
            await self._appliquer_sauvegarde_hub(agent_id(self.entry.entry_id), actif)
        except Exception as err:   # noqa: BLE001 : au mieux ; la sauvegarde native n'est jamais touchée
            _LOGGER.info("Sauvegarde ZeloLar : planification non modifiée : %s", err)

    async def _envoyer_cle_sauvegarde(self) -> None:
        """Remet au hub la clé de chiffrement des sauvegardes (conservée chiffrée dans la fiche) : sans elle, une copie distante ne peut pas être restaurée."""
        self._cle_envoyee = True   # une seule tentative à la fois ; remis à False en cas d'échec
        try:
            from homeassistant.components.backup import DATA_MANAGER
            from .backup import backup_url
            manager = self.hass.data.get(DATA_MANAGER)
            cb = manager.config.data.create_backup if manager is not None else None
            params = (dict(cb.to_dict()) if hasattr(cb, "to_dict") else dict(cb or {}))
            key = params.get("password")
            if not key:
                self._cle_envoyee = False
                return
            async with async_get_clientsession(self.hass).post(
                backup_url(self.entry.data[CONF_URL]), params={"op": "key"}, json={"key": key},
                headers={"Authorization": f"Bearer {self.entry.data[CONF_TOKEN]}"}, timeout=aiohttp.ClientTimeout(total=20),
            ) as resp:
                if resp.status != 200:
                    self._cle_envoyee = False
        except Exception as err:   # noqa: BLE001
            self._cle_envoyee = False
            _LOGGER.info("Clé de sauvegarde non remise au hub : %s", err)

    async def _appliquer_sauvegarde_hub(self, aid: str, actif: bool) -> None:
        """Ajoute (ou retire) la copie distante aux sauvegardes automatiques de HA, chiffrées par un mot de passe propre à l'installation."""
        import secrets
        from homeassistant.components.backup import DATA_MANAGER
        manager = self.hass.data.get(DATA_MANAGER)
        if manager is None:
            return
        cb = manager.config.data.create_backup
        params = dict(cb.to_dict()) if hasattr(cb, "to_dict") else dict(cb)
        agents = [a for a in (params.get("agent_ids") or []) if a != aid]
        if actif:
            agents.append(aid)
            if not params.get("password"):
                params["password"] = secrets.token_urlsafe(18)   # affiché dans HA : Paramètres > Système > Sauvegardes (kit de secours à conserver)
        params["agent_ids"] = agents
        manager.config.update(create_backup=params)
        self._cle_envoyee = False   # nouvelle clé éventuelle : remise au hub au prochain signal

    async def _definir_sauvegarde_auto(self) -> str:
        """Sauvegarde native de HA activée par défaut (tous les jours à 03:00, 7 copies, stockage local) sur une installation qui n'a rien configuré.
        Un réglage existant n'est jamais écrasé. Au mieux : l'API interne de HA change d'une version à l'autre (planification par « state » ou par « recurrence »),
        donc aucune classe n'est importée en dur et plusieurs formes sont essayées ; l'échec est journalisé."""
        try:
            import homeassistant.components.backup.config as cfg
            from homeassistant.components.backup import DATA_MANAGER
            manager = self.hass.data.get(DATA_MANAGER)
            if manager is None:
                return "sauvegarde HA absente"
            data = manager.config.data

            def jamais() -> bool:
                sched = data.schedule
                for champ in ("recurrence", "state"):
                    v = getattr(sched, champ, None)
                    if v is not None:
                        return str(getattr(v, "value", v)).lower() == "never"
                return True

            if getattr(data, "automatic_backups_configured", False):
                return "déjà configurée"
            if not jamais():
                manager.config.update(automatic_backups_configured=True)   # planification existante conservée ; on marque seulement la configuration comme faite
                return "planification existante conservée"
            agents = [a for a in manager.backup_agents if a.endswith(".local")]
            if not agents:
                return "aucun stockage local"
            create = {"agent_ids": agents, "include_addons": None, "include_all_addons": True, "include_database": True,
                      "include_folders": None, "name": None,
                      "password": getattr(data.create_backup, "password", None)}   # garde un mot de passe déjà généré
            t = datetime.time(3, 0)
            rec, st = getattr(cfg, "ScheduleRecurrence", None), getattr(cfg, "ScheduleState", None)
            essais = [
                {"recurrence": rec.DAILY if rec is not None else "daily", "time": t, "days": []},
                {"state": st.DAILY if st is not None else "daily", "time": t},
            ]
            derniere: Exception | None = None
            for sched in essais:
                try:
                    manager.config.update(create_backup=create, schedule=sched, retention={"copies": 7, "days": None}, automatic_backups_configured=True)
                except Exception as err:   # noqa: BLE001 : forme d'API différente selon la version de HA : on essaie la suivante
                    derniere = err
                    continue
                if not jamais():
                    return "activée : tous les jours à 03:00, 7 copies"
                derniere = RuntimeError("planification restée sur « jamais »")
            return f"non configurée ({type(derniere).__name__}: {derniere})"
        except Exception as err:   # noqa: BLE001 : HA plus ancien ou API interne changée : sans conséquence
            return f"non configurée ({type(err).__name__}: {err})"

    async def _retirer_http_importe(self, _now=None) -> None:
        """HA 2026.8+ : le bloc http: du package a été importé dans l'interface (entrée « http »), le bloc YAML n'a plus lieu d'être : on le retire (réparation « configuration YAML HTTP ignorée »)."""
        if not self.hass.config_entries.async_entries("http"):
            return
        if await self.hass.async_add_executor_job(remove_imported_http_block, Path(self.hass.config.config_dir)):
            _LOGGER.info("Bloc http: de ZeloLar retiré de configuration.yaml (déjà importé dans l'interface de Home Assistant)")

    async def _modules_affichage(self, auto: bool = False) -> dict[str, Any]:
        """Installe / met à jour les modules d'affichage servis par le hub (voir frontend.py). Au mieux : ne fait jamais échouer l'installation du package."""
        try:
            res = await async_install_frontend(self.hass, async_get_clientsession(self.hass), self.entry.data[CONF_URL], self.entry.data[CONF_TOKEN])
        except Exception as err:   # noqa: BLE001
            _LOGGER.warning("Modules d'affichage : %s", err)
            res = {"modules": {"hub": f"erreur : {err}"}, "sha": ""}
        self.mods_result = {**res, "auto": auto, "ts": int(time.time()), "hub_sha": self.mods_hub}
        if res.get("sha"):
            self.mods_local = res["sha"]
            await self._save()
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)
        return res["modules"]

    @property
    def modules_outdated(self) -> bool:
        return bool(self.mods_hub and self.package.get("installed_ts") and self.mods_hub != self.mods_local)

    async def _base_si_installe(self, _now=None) -> None:
        """Une fois le package installé : s'assure que les intégrations de base existent (cas d'un package installé avant leur ajout). Réessaie à chaque démarrage tant qu'une manque."""
        if self.package.get("installed_ts") and self.package.get("base_v") != BASE_V:
            await self.async_integrations_base()
        if self.package.get("installed_ts") and not self.mods_local and self.mods_hub:
            await self._modules_affichage()      # première installation des modules (les mises à jour suivantes : ordres autorisés, voir async_send)

    async def async_integrations_base(self) -> dict[str, str]:
        """Ajoute (si absentes) les intégrations natives sans identifiant qui alimentent le socle (vue Système, météo). Renvoie {domaine: résultat}.
        Au mieux : une erreur ici ne fait jamais échouer l'installation ; le détail est dans le journal et dans la réponse du service."""
        from homeassistant.config_entries import SOURCE_USER
        cfg = self.hass.config
        liste = (("systemmonitor", {}), ("uptime", {}), ("ping", {"host": "1.1.1.1"}), ("speedtestdotnet", {}), ("dnsip", {}),
                 ("met", {"name": "Maison", "location": {"latitude": cfg.latitude, "longitude": cfg.longitude}, "latitude": cfg.latitude, "longitude": cfg.longitude, "elevation": int(cfg.elevation or 0)}))

        def remplir(schema, forces: dict) -> dict:
            """Construit la saisie d'un formulaire depuis son schéma : valeurs forcées si la clé existe, sinon valeur par défaut ; descend dans les sections."""
            saisie: dict = {}
            for cle, val in (getattr(schema, "schema", None) or {}).items():
                nom = str(cle)
                sous = getattr(val, "schema", None)
                if sous is not None and hasattr(sous, "schema"):   # section de formulaire
                    saisie[nom] = remplir(sous, forces)
                    continue
                if nom in forces:
                    saisie[nom] = forces[nom]
                    continue
                dflt = getattr(cle, "default", None)
                if callable(dflt):
                    try:
                        v = dflt()
                    except Exception:   # noqa: BLE001
                        v = None
                    if v is not None and type(v).__name__ != "UndefinedType":
                        saisie[nom] = v
            return saisie

        bilan: dict[str, str] = {}
        for domaine, donnees in liste:
            cles = ""
            try:
                if self.hass.config_entries.async_entries(domaine):
                    bilan[domaine] = "déjà présente"
                    continue
                res = await self.hass.config_entries.flow.async_init(domaine, context={"source": SOURCE_USER})
                for _ in range(4):
                    if res.get("type") != "form":
                        break
                    schema = res.get("data_schema")
                    cles = ",".join(str(k) for k in (getattr(schema, "schema", None) or {}))
                    res = await self.hass.config_entries.flow.async_configure(res["flow_id"], remplir(schema, donnees))
                if res.get("type") == "create_entry":
                    bilan[domaine] = "ajoutée"
                else:
                    bilan[domaine] = f"non ajoutée : {res.get('type')} {res.get('reason') or res.get('errors') or res.get('step_id') or ''}".strip()
                    if res.get("flow_id") and res.get("type") == "form":
                        ret = self.hass.config_entries.flow.async_abort(res["flow_id"])
                        if hasattr(ret, "__await__"):
                            await ret
            except Exception as err:   # noqa: BLE001
                bilan[domaine] = f"erreur : {type(err).__name__}: {err} (champs : {cles})"
        manque = {d: r for d, r in bilan.items() if not r.startswith(("ajoutée", "déjà"))}
        _LOGGER.warning("Intégrations de base : %s", bilan) if manque else _LOGGER.info("Intégrations de base : %s", bilan)
        if not manque:
            self.package = {**self.package, "base_v": BASE_V}
            await self._save()
        return bilan

    async def _check_config(self, ignore_new_integrations: bool) -> list[str]:
        """Valide /config tel qu'il est maintenant sur le disque. Les intégrations qu'on vient d'ajouter ne sont connues qu'après redémarrage : leurs erreurs « introuvable » sont ignorées."""
        from homeassistant.helpers.check_config import async_check_ha_config_file
        result = await async_check_ha_config_file(self.hass)
        out = []
        for e in getattr(result, "errors", []) or []:
            msg = str(getattr(e, "message", e))
            low = msg.lower()
            if ignore_new_integrations and ("pyscript" in low or "alert2" in low) and ("integration" in low or "not found" in low or "no longer" in low):
                continue
            out.append(msg)
        return out

    @callback
    def start(self) -> None:
        @callback
        def _started(_hass) -> None:
            self._unsubs.append(async_track_state_change_event(self.hass, [STYLE_ENTITY], self._style_change))
            self._unsubs.append(async_track_state_change_event(self.hass, [LANGUE_ENTITY], self._langue_change))
            self._unsubs.append(async_track_state_change_event(self.hass, [LANGUE_CONFIRMER, LANGUE_ANNULER], self._langue_bouton))
            self._unsubs.append(async_call_later(self.hass, START_DELAY, self._first))
            self._unsubs.append(async_track_time_interval(self.hass, self._tick, timedelta(seconds=SEND_INTERVAL)))
            self._unsubs.append(async_track_time_interval(self.hass, self._poll, timedelta(seconds=POLL_INTERVAL)))
            self._unsubs.append(async_call_later(self.hass, START_DELAY + 90, self._noms_registre_cb))
            self._unsubs.append(async_call_later(self.hass, START_DELAY + 120, self._auto_package))
            self._unsubs.append(async_call_later(self.hass, START_DELAY + 180, self._base_si_installe))
            self._unsubs.append(async_call_later(self.hass, START_DELAY + 240, self._retirer_http_importe))
            self._unsubs.append(async_call_later(self.hass, SMOKE_DELAY, self._test_apres_installation))
            self._unsubs.append(async_track_time_interval(self.hass, self._auto_package, timedelta(hours=6)))
        self._unsubs.append(async_at_started(self.hass, _started))

    @callback
    def stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    async def _auto_package(self, _now) -> None:
        """Même code partout : si le hub a un package pour cette installation et qu'il est nouveau, il est déposé dans /config/zelolar_package (jamais activé).
        Aucun package (installations existantes), hub injoignable, erreur : silence, rien n'est touché."""
        try:
            res = await async_fetch_package(self.hass, async_get_clientsession(self.hass), self.entry.data[CONF_URL], self.entry.data[CONF_TOKEN], str(self.package.get("sha256", "")))
        except PackageNone:
            return
        except PackageError as err:
            _LOGGER.debug("Vérification du package : %s", err)
            return
        if res:
            self.package = {**{k: v for k, v in self.package.items() if k in CLES_INSTALLATION}, **res}   # garde la trace de ce qui est installé
            await self._save()
            async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    async def _test_apres_installation(self, _now=None) -> None:
        """Test automatique : une seule fois après chaque installation du package, quand Home Assistant a redémarré et que les modules ont eu le temps
        de charger (SMOKE_DELAY). Lit le diagnostic du package (pyscript.diagnostic_executer) et quelques points simples ; le résultat part au hub avec
        le prochain envoi (champ « sm »). Ne modifie rien et ne bloque jamais."""
        sha = str(self.package.get("installed_sha") or "")
        its = int(self.package.get("installed_ts") or 0)
        if not sha or not its or int((self.package.get("smoke") or {}).get("its") or 0) == its:
            return
        ko: list[str] = []
        n = 0
        n += 1
        if not self.hass.services.has_service("pyscript", "diagnostic_executer"):
            ko.append("pyscript absent ou package incomplet (service de diagnostic introuvable)")
        else:
            try:
                rep = await self.hass.services.async_call("pyscript", "diagnostic_executer", {}, blocking=True, return_response=True)
                diag = rep if isinstance(rep, dict) else {}
                if "pyscript.diagnostic_executer" in diag and isinstance(diag["pyscript.diagnostic_executer"], dict):
                    diag = diag["pyscript.diagnostic_executer"]
                n += 2
                for t in list(diag.get("ko") or [])[:6]:
                    ko.append(str(t)[:140])
                if not diag:
                    ko.append("diagnostic sans réponse")
            except Exception as err:  # noqa: BLE001 - le résultat est rapporté au hub
                ko.append(f"diagnostic en erreur : {type(err).__name__}")
        n += 1
        if self.hass.states.get(LANGUE_ENTITY) is None:
            ko.append("réglage de langue absent (package non chargé)")
        n += 1
        if self.last.get("state") != "ok":
            ko.append("hub injoignable pendant le test")
        self.package = {**self.package, "smoke": {"ts": int(time.time()), "its": its, "pv": sha[:8], "n": n, "ko": ko[:8]}}
        await self._save()
        _LOGGER.info("Test après installation : %s contrôle(s), %s point(s) à voir", n, len(ko))

    async def _first(self, _now) -> None:
        await self.async_send()

    async def _tick(self, _now) -> None:
        await self.async_send()

    async def _poll(self, _now) -> None:
        """Interrogation légère du hub : il ne répond que s'il attend un accès administrateur (« Ouvrir HA »)."""
        if not self.orders_enabled:
            return
        try:
            async with async_get_clientsession(self.hass).get(
                self.entry.data[CONF_URL], params={"poll": "1"}, headers={"Authorization": f"Bearer {self.entry.data[CONF_TOKEN]}"},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                data = await resp.json(content_type=None) if resp.status == 200 else {}
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
            _LOGGER.debug("Interrogation du hub impossible : %s", err)
            return
        commands = data.get("commands") if isinstance(data, dict) else None
        if commands:
            self.entry.async_create_background_task(self.hass, self._run_commands(commands), "zelolar_hub_poll_commands")

    async def _expire_grants(self) -> None:
        """Supprime les accès administrateur temporaires échus (aussi après un redémarrage de HA)."""
        for login, g in list(self.grants.items()):
            if float(g.get("expires", 0)) <= time.time():
                await self._revoke_admin(login)

    async def _revoke_admin(self, login: str) -> bool:
        """Supprime un compte temporaire créé par le hub (jamais un autre)."""
        if not _ACCESS_LOGIN.match(login):
            return False
        g = self.grants.pop(login, None)
        try:
            prov = next((p for p in self.hass.auth.auth_providers if p.type == "homeassistant"), None)
            if g and g.get("user_id"):
                user = await self.hass.auth.async_get_user(g["user_id"])
                if user is not None and not user.is_owner:
                    await self.hass.auth.async_remove_user(user)
            if prov is not None:
                await prov.async_initialize()
                try:
                    await prov.async_remove_auth(login)
                except Exception:  # noqa: BLE001 - déjà supprimé avec l'utilisateur
                    pass
        finally:
            await self._save()
        return True

    async def _grant_admin(self, login: str, password: str, ttl: int) -> bool:
        """Crée un compte administrateur temporaire (nom et mot de passe fournis par le hub)."""
        if not _ACCESS_LOGIN.match(login) or len(password) < 16 or login in self.grants:
            _LOGGER.warning("Accès administrateur refusé : identifiant ou mot de passe reçu invalide, ou accès déjà créé (%s)", login)
            return False
        prov = next((p for p in self.hass.auth.auth_providers if p.type == "homeassistant"), None)
        if prov is None:
            _LOGGER.warning("Accès administrateur impossible : le fournisseur d'authentification « homeassistant » est absent (fournisseurs : %s)", [p.type for p in self.hass.auth.auth_providers])
            return False
        await prov.async_initialize()
        await prov.async_add_auth(login, password)
        creds = await prov.async_get_or_create_credentials({"username": login})
        user = await self.hass.auth.async_create_user(f"ZeloLar {login}", group_ids=[GROUP_ID_ADMIN])
        await self.hass.auth.async_link_user(user, creds)
        self.grants[login] = {"user_id": user.id, "expires": time.time() + max(300, min(ttl, MAX_ACCESS_TTL))}
        await self._save()
        self._unsubs.append(async_call_later(self.hass, max(300, min(ttl, MAX_ACCESS_TTL)) + 5, self._expire_cb))
        return True

    async def _expire_cb(self, _now) -> None:
        await self._expire_grants()

    async def async_send(self) -> None:
        """Envoie l'état. Les ordres reçus sont exécutés en tâche de fond."""
        await self._expire_grants()
        async with self._lock:
            payload = build_payload(self.hass, options_from_entry(self.entry), self.boot_ts, self.results, await repair_titles(self.hass))
            payload["ord"] = bool(self.orders_enabled)   # le hub sait si cette installation accepte les ordres de mise à jour
            self.dash_local = await self.hass.async_add_executor_job(local_dashboard_sha, Path(self.hass.config.config_dir))
            if self.dash_local:
                payload["dv"] = self.dash_local          # version du tableau de bord installé : le hub l'affiche et sait si elle est à jour
            st_key = self._style_dashboard()
            if st_key:
                payload["st"] = st_key               # style du tableau de bord choisi dans HA (le hub le reprend s'il a changé)
            lg_key = self._langue_choisie()
            if lg_key:
                payload["lg"] = lg_key               # langue choisie dans HA (le hub la reprend si elle a changé)
            if self.package.get("installed_sha"):
                payload["pv"] = str(self.package["installed_sha"])[:8]   # début de la somme du package installé : le hub signale un package à réinstaller
            sm = self.package.get("smoke")
            if isinstance(sm, dict) and sm.get("ts") and sm.get("pv") == str(self.package.get("installed_sha") or "")[:8]:
                payload["sm"] = {"ts": int(sm["ts"]), "pv": str(sm["pv"]), "n": int(sm.get("n") or 0), "ko": [str(x)[:140] for x in (sm.get("ko") or [])[:8]]}   # test après installation
            r = self.dash_result
            if r and r.get("ts"):
                # issue de la dernière mise à jour du tableau de bord : le hub affiche un refus (sinon il n'est visible que dans le journal de HA)
                payload["dr"] = {"ok": bool(r.get("ok")), "e": str(r.get("error") or "")[:200], "ts": int(r["ts"]), "sha": str(r.get("hub_sha") or "")[:8], "auto": bool(r.get("auto"))}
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
                    if ok and "tunnel" in data:
                        self.tunnel_ready = bool(data["tunnel"])
                    if ok and "dash" in data:
                        self.dash_hub = str(data["dash"] or "").lower()
                    if ok and isinstance(data.get("dsh"), dict):
                        self.dsh_hub = {str(k): str(v).lower() for k, v in data["dsh"].items() if k in STYLES_DASH}
                    if ok and "pkg" in data:
                        self.pkg_hub = str(data["pkg"] or "").lower()
                        self.pkg_name_hub = str(data.get("pkn") or "")
                        try:
                            self.pkg_nos = {str(k): int(v) for k, v in dict(data.get("pkr") or {}).items()}
                            self.pkg_next = int(data.get("pkx") or 0)
                        except (TypeError, ValueError):
                            self.pkg_nos, self.pkg_next = {}, 0
                    if ok and data.get("style") in STYLES_DASH:
                        self.entry.async_create_background_task(self.hass, self._appliquer_style(str(data["style"])), "zelolar_hub_style")
                    if ok and data.get("langue") in LANGUES:
                        self.lang_hub = str(data["langue"])
                        self.entry.async_create_background_task(self.hass, self._aligner_langue(self.lang_hub), "zelolar_hub_langue")
                    if ok and "mods" in data:
                        self.mods_hub = str(data["mods"] or "").lower()
                    if ok and self.save_hub and not self._cle_envoyee:
                        self.entry.async_create_background_task(self.hass, self._envoyer_cle_sauvegarde(), "zelolar_hub_save_key")
                    if ok and "save" in data and (bool(data["save"]) != self.save_hub or (not self._sauvegarde_verifiee and bool(data["save"]))):
                        # changement dans la fiche, ou premier signal depuis le démarrage avec l'option active : (ré)applique agent, planification et mot de passe
                        self._sauvegarde_verifiee = True
                        self.entry.async_create_background_task(self.hass, self._changer_sauvegarde_hub(bool(data["save"])), "zelolar_hub_save")
                    self.last = {"state": "ok" if ok else "erreur", "error": None if ok else (data.get("error") or f"HTTP {resp.status}"),
                                 "ts": data.get("ts"), "commands": commands}
            except (aiohttp.ClientError, asyncio.TimeoutError) as err:
                self.last = {"state": "erreur", "error": f"{type(err).__name__}", "ts": None, "commands": []}
                _LOGGER.debug("Envoi au hub impossible : %s", err)
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)
        if commands:
            self.entry.async_create_background_task(self.hass, self._run_commands(commands), "zelolar_hub_commands")
        if self.orders_enabled and self.dsh_hub and not self._styles_busy and await self.hass.async_add_executor_job(read_styles_index, Path(self.hass.config.config_dir)) != self.dsh_hub:
            # copies locales des styles absentes ou périmées : on les télécharge (le choix du client s'applique ensuite sans attendre le hub)
            self.entry.async_create_background_task(self.hass, self._maj_copies_styles(), "zelolar_hub_styles")
        if self.dashboard_outdated and self.orders_enabled and not self._dash_failed_recently():
            # le client a autorisé les ordres du hub : le tableau de bord se met à jour seul (sinon : bouton ou service)
            self.entry.async_create_background_task(self.hass, self.async_update_dashboard(True), "zelolar_hub_dashboard")
        if self.modules_outdated and self.orders_enabled and time.time() - float(self.mods_result.get("ts") or 0) > 3600:
            # mise à jour des modules d'affichage décidée sur le hub : appliquée seule si les ordres sont autorisés (au plus une tentative par heure)
            self.entry.async_create_background_task(self.hass, self._modules_affichage(True), "zelolar_hub_modules")

    async def _maj_copies_styles(self) -> None:
        """Télécharge les tableaux de bord de tous les styles et les garde dans /config/.zelolar_styles/."""
        self._styles_busy = True
        try:
            styles = await async_fetch_styles(async_get_clientsession(self.hass), self.entry.data[CONF_URL], self.entry.data[CONF_TOKEN])
            await self.hass.async_add_executor_job(write_styles_cache, Path(self.hass.config.config_dir), styles)
            _LOGGER.info("Copies locales des styles du tableau de bord mises à jour (%s)", ", ".join(sorted(styles)))
        except (PackageError, PackageNone, OSError) as err:
            _LOGGER.debug("Copies locales des styles non mises à jour : %s", err)
        finally:
            self._styles_busy = False
        # le style choisi s'applique maintenant si besoin (copie arrivée après le choix)
        await self._appliquer_style_local(informer=False)

    @callback
    def _style_change(self, _event) -> None:
        """Le client (ou le hub) a changé le sélecteur : bascule immédiate sur la copie locale, puis le hub en est informé."""
        self.entry.async_create_background_task(self.hass, self._appliquer_style_local(informer=True), "zelolar_hub_style_local")

    async def _appliquer_style_local(self, informer: bool) -> None:
        key = self._style_dashboard()
        if not key:
            return
        async with self._style_lock:
            sha = (await self.hass.async_add_executor_job(read_styles_index, Path(self.hass.config.config_dir))).get(key)
            local = await self.hass.async_add_executor_job(local_dashboard_sha, Path(self.hass.config.config_dir))
            if not sha or not local or sha == local:
                if informer and sha and sha == local:
                    await self._informer_hub()
                return
            try:
                res = await self.hass.async_add_executor_job(apply_style_cache, Path(self.hass.config.config_dir), key)
            except (PackageError, PackageNone, OSError) as err:
                _LOGGER.debug("Style %s non appliqué localement : %s", key, err)
                return
            self.dash_local = res["sha256"]
            self.dash_result = {**res, "auto": True, "ts": int(time.time()), "hub_sha": self.dash_hub}
            _LOGGER.info("Style du tableau de bord appliqué localement : %s", key)
            for path in ("zelolar-app", "zelolar-admin"):
                self.hass.bus.async_fire("lovelace_updated", {"url_path": path})   # les pages ouvertes rechargent leur configuration
        if informer:
            await self._informer_hub()

    async def _informer_hub(self) -> None:
        """Le hub apprend le choix tout de suite. Court délai (plusieurs choix d'affilée = un seul envoi) ; le hub refuse deux envois à moins de 20 s : un nouvel essai suit."""
        await asyncio.sleep(3)
        await self.async_send()
        if "rapproch" in str((self.last or {}).get("error") or ""):
            await asyncio.sleep(22)
            await self.async_send()

    def _style_dashboard(self) -> str:
        """Style de tableau de bord choisi dans HA (input_select.zelolar_style : options dans l'ordre glass, vintage, epure, nature) ; '' si l'entité est absente."""
        st = self.hass.states.get(STYLE_ENTITY)
        opts = list(st.attributes.get("options") or []) if st else []
        if st is None or st.state not in opts or opts.index(st.state) >= len(STYLES_DASH):
            return ""
        return STYLES_DASH[opts.index(st.state)]

    async def _appliquer_style(self, cle: str) -> None:
        """Le hub fait foi : aligne l'input_select de HA sur le style de la fiche (choix du client ou de l'administrateur)."""
        st = self.hass.states.get(STYLE_ENTITY)
        opts = list(st.attributes.get("options") or []) if st else []
        i = STYLES_DASH.index(cle)
        if st is None or i >= len(opts) or st.state == opts[i]:
            return
        try:
            await self.hass.services.async_call("input_select", "select_option", {"entity_id": STYLE_ENTITY, "option": opts[i]}, blocking=False)
        except Exception as err:  # noqa: BLE001 - sans effet sur le reste du signal de vie
            _LOGGER.debug("Style du tableau de bord non appliqué : %s", err)

    def _langue_choisie(self) -> str:
        """Langue choisie dans HA (input_select.zelolar_langue : options dans l'ordre fr, pt, en) ; '' si l'entité est absente."""
        st = self.hass.states.get(LANGUE_ENTITY)
        opts = list(st.attributes.get("options") or []) if st else []
        if st is None or st.state not in opts or opts.index(st.state) >= len(LANGUES):
            return ""
        return LANGUES[opts.index(st.state)]

    def _langue_voulue(self) -> str:
        """Langue dans laquelle installer le package : le choix fait dans HA, sinon ce que sert le hub."""
        return self._langue_choisie() or self.lang_hub

    @callback
    def _noms_registre_cb(self, _now=None) -> None:
        self.entry.async_create_background_task(self.hass, self._noms_registre(), "zelolar_hub_noms_registre")

    async def _noms_registre(self) -> None:
        """Aligne le nom des entités sur la langue choisie. Les tableaux de bord affichent le nom du registre d'entités, qui reste sur celui de la
        langue précédente : on le fixe depuis data/zelolar_noms.json du package. Un nom que le client a mis lui-même n'est jamais touché."""
        lg = self._langue_choisie() or str(self.package.get("lang_applied") or "") or self.lang_hub
        if lg not in LANGUES:
            return
        chemin = Path(self.hass.config.config_dir) / "data" / "zelolar_noms.json"
        try:
            noms = json.loads(await self.hass.async_add_executor_job(chemin.read_text, "utf-8"))
        except (OSError, ValueError):
            return
        reg = er.async_get(self.hass)
        n = 0
        for eid, par_langue in noms.items():
            voulu = par_langue.get(lg)
            ent = reg.async_get(eid)
            if not voulu or ent is None or ent.name == voulu:
                continue
            if ent.name is not None and ent.name not in par_langue.values():
                continue   # nom choisi par le client
            reg.async_update_entity(eid, name=voulu)
            n += 1
        if n:
            _LOGGER.info("Noms des entités alignés sur la langue %s : %d", lg, n)

    async def _aligner_langue(self, lg: str) -> None:
        """Le hub fait foi : aligne le sélecteur de HA sur la langue de la fiche (choix du client ou de l'administrateur). Jamais juste après un choix local."""
        if time.time() - self._lg_local_ts < DELAI_LANGUE_LOCAL:
            return
        st = self.hass.states.get(LANGUE_ENTITY)
        opts = list(st.attributes.get("options") or []) if st else []
        i = LANGUES.index(lg)
        if st is None or i >= len(opts) or st.state == opts[i]:
            return
        try:
            await self.hass.services.async_call("input_select", "select_option", {"entity_id": LANGUE_ENTITY, "option": opts[i]}, blocking=False)
        except Exception as err:  # noqa: BLE001 - sans effet sur le reste du signal de vie
            _LOGGER.debug("Langue non alignée : %s", err)

    @callback
    def _langue_change(self, event) -> None:
        """Le sélecteur de langue a changé (client dans HA, ou hub qui l'aligne) : le package passe dans cette langue."""
        old = event.data.get("old_state")
        if old is None or old.state in ("unknown", "unavailable"):
            return   # création ou restauration du sélecteur au démarrage : aucun changement de langue
        if event.context is not None and event.context.user_id:
            # Choix d'une personne dans HA : le changement redémarre HA, il n'a lieu qu'après confirmation (bouton de la carte d'information).
            self._lg_local_ts = time.time()   # le hub ne réaligne pas le sélecteur pendant que la personne décide
            lg = self._langue_choisie()
            if lg and lg != self.package.get("lang_applied"):
                self._statut_langue(lg, "confirmation")
            else:
                self._effacer_statut_langue()
            return
        elif not self.orders_enabled:
            return   # alignement venant du hub : seulement si le client autorise ses ordres
        self.entry.async_create_background_task(self.hass, self._changer_langue(), "zelolar_hub_langue_local")

    def _effacer_statut_langue(self) -> None:
        self.hass.states.async_remove("sensor.zelolar_langue_statut")

    @callback
    def _langue_bouton(self, event) -> None:
        """Boutons « Confirmer » / « Annuler » de la carte d'information du changement de langue."""
        new = event.data.get("new_state")
        if new is None or event.data.get("old_state") is None or new.state in ("unknown", "unavailable"):
            return
        if event.data.get("entity_id") == LANGUE_ANNULER:
            self._effacer_statut_langue()
            appliquee = str(self.package.get("lang_applied") or "")
            st = self.hass.states.get(LANGUE_ENTITY)
            opts = list(st.attributes.get("options") or []) if st else []
            if appliquee in LANGUES and LANGUES.index(appliquee) < len(opts):
                self.hass.async_create_task(self.hass.services.async_call("input_select", "select_option", {"entity_id": LANGUE_ENTITY, "option": opts[LANGUES.index(appliquee)]}))
            return
        st = self.hass.states.get("sensor.zelolar_langue_statut")
        if st is None or st.attributes.get("etape") != "confirmation":
            return
        self._lg_local_ts = time.time()
        self.entry.async_create_background_task(self.hass, self._changer_langue(), "zelolar_hub_langue_local")

    def _statut_langue(self, lg: str, etat: str) -> None:
        """Explique au client, sur le tableau de bord (carte conditionnelle des vues Apparence), ce qui se passe après son choix de langue."""
        msg = {
            "fr": {"confirmation": "**Passer la langue en {cible} ?** Home Assistant va redémarrer : l'écran se fige environ une minute et le changement prend 3 à 4 minutes en tout. Confirmez pour continuer, ou annulez pour garder la langue actuelle.",
                   "en cours": "**Changement de langue en cours.** Le package est recopié dans la nouvelle langue, puis Home Assistant redémarre tout seul (environ une minute). Comptez 3 à 4 minutes en tout : l'écran peut rester dans l'ancienne langue ou se figer un moment. Actualisez la page ensuite.",
                   "redémarrage": "**Home Assistant redémarre dans un instant.** L'écran va se figer environ une minute. Actualisez la page ensuite : tout sera en {cible}.",
                   "erreur": "**Le changement de langue n'a pas pu être fait.** La langue précédente est conservée. Réessayez dans quelques minutes."},
            "pt": {"confirmation": "**Mudar o idioma para {cible}?** O Home Assistant vai reiniciar: a tela trava por cerca de um minuto e a mudança leva de 3 a 4 minutos no total. Confirme para continuar ou cancele para manter o idioma atual.",
                   "en cours": "**Mudança de idioma em andamento.** O pacote é copiado no novo idioma e depois o Home Assistant reinicia sozinho (cerca de um minuto). Conte com 3 a 4 minutos no total: a tela pode ficar no idioma anterior ou travar por um momento. Atualize a página depois.",
                   "redémarrage": "**O Home Assistant vai reiniciar em instantes.** A tela vai travar por cerca de um minuto. Atualize a página depois: tudo estará em {cible}.",
                   "erreur": "**Não foi possível mudar o idioma.** O idioma anterior foi mantido. Tente de novo em alguns minutos."},
            "en": {"confirmation": "**Change the language to {cible}?** Home Assistant will restart: the screen freezes for about a minute and the whole change takes 3 to 4 minutes. Confirm to continue, or cancel to keep the current language.",
                   "en cours": "**Language change in progress.** The package is copied in the new language, then Home Assistant restarts by itself (about a minute). Allow 3 to 4 minutes in all: the screen may stay in the previous language or freeze for a moment. Refresh the page afterwards.",
                   "redémarrage": "**Home Assistant is about to restart.** The screen will freeze for about a minute. Refresh the page afterwards: everything will be in {cible}.",
                   "erreur": "**The language could not be changed.** The previous language was kept. Please try again in a few minutes."},
        }
        # Le message s'affiche dans la langue que la personne lit encore (celle d'avant le choix), pas dans la langue cible.
        if etat == "confirmation":
            appliquee = str(self.package.get("lang_applied") or "")
            self._lg_msg = appliquee if appliquee in msg else lg
        lg_msg = getattr(self, "_lg_msg", None) or lg
        try:
            self.hass.states.async_set("sensor.zelolar_langue_statut", etat, {"message": msg[lg_msg][etat].replace("{cible}", CIBLES[lg_msg][lg]), "etape": etat, "friendly_name": "Changement de langue"})
            if etat == "erreur":
                async_call_later(self.hass, 300, lambda _now: self._effacer_statut_langue())
        except (KeyError, ValueError):
            pass

    async def _sauvegarde_avant_langue(self) -> None:
        """Point de restauration avant de réécrire les fichiers et de redémarrer (service du module Sauvegarde de HA, avec ses réglages).
        Jamais bloquant : sans service, en erreur ou au-delà de 10 min, le changement de langue continue."""
        for svc in ("create_automatic", "create"):
            if not self.hass.services.has_service("backup", svc):
                continue
            self._set_install("en cours", "sauvegarde avant changement de langue")
            try:
                await asyncio.wait_for(self.hass.services.async_call("backup", svc, {}, blocking=True), 600)
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Sauvegarde avant changement de langue impossible : %s", err)
            return

    async def _langue_profils(self, lg: str) -> None:
        """Aligne la langue du profil de chaque utilisateur HA (mots natifs : Indisponible, Inconnu, menus...) sur la langue ZeloLar choisie.
        Sans effet, sans erreur, si cette version de HA n'offre pas le stockage utilisateur du frontend."""
        code = {"fr": "fr", "pt": "pt-BR", "en": "en"}.get(lg)
        if not code:
            return
        try:
            from homeassistant.components.frontend.storage import async_user_store
        except ImportError as err:
            _LOGGER.warning("Langue des profils : stockage utilisateur du frontend introuvable (%s)", err)
            return
        try:
            for user in await self.hass.auth.async_get_users():
                if user.system_generated or not user.is_active:
                    continue
                res = await async_user_store(self.hass, user.id)
                if isinstance(res, tuple):   # anciennes versions de HA : (store, données)
                    store, data = res
                    actuel = data.get("language")
                    valeur = dict(actuel) if isinstance(actuel, dict) else {}
                    if valeur.get("language") == code:
                        continue
                    valeur["language"] = code
                    data["language"] = valeur
                    store.async_delay_save(lambda d=data: d, 1)
                elif hasattr(res, "async_set_item") and hasattr(res, "data"):   # versions récentes : objet UserStore
                    actuel = (res.data or {}).get("language")
                    valeur = dict(actuel) if isinstance(actuel, dict) else {}
                    if valeur.get("language") == code:
                        continue
                    valeur["language"] = code
                    await res.async_set_item("language", valeur)
                else:
                    _LOGGER.warning("Langue des profils : API du stockage utilisateur inattendue (%s)", type(res).__name__)
                    return
                _LOGGER.info("Langue du profil %s : %s", user.name, code)
        except Exception as err:  # noqa: BLE001 - confort d'affichage, jamais bloquant
            _LOGGER.warning("Langue des profils non alignée : %s: %s", type(err).__name__, err)

    async def _changer_langue(self) -> None:
        """Recopie les noms, textes et pont d'alertes de la langue choisie (variantes du package), informe le hub, puis redémarre HA."""
        lg = self._langue_choisie()
        if not lg or not self.package.get("installed_ts"):
            return
        async with self._lang_lock:
            if lg == self.package.get("lang_applied"):
                await self._informer_hub()
                return
            name = str(self.package.get("name", ""))
            stem = name[:-4] if name.endswith(".zip") else name
            cfg_dir = Path(self.hass.config.config_dir)
            if not stem or not await self.hass.async_add_executor_job(langue_disponible, cfg_dir / FOLDER / stem, lg):
                _LOGGER.warning("Langue %s : ce package n'a pas de variante de langue, réinstaller le package", lg)
                return
            if self.install["state"] == "en cours":
                return
            self._set_install("en cours", f"changement de langue : {lg}")
            self._statut_langue(lg, "en cours")
            await self._sauvegarde_avant_langue()
            try:
                res = await self._install_package(False, lg)
            except Exception as err:  # noqa: BLE001
                res = {"ok": False, "error": f"{type(err).__name__}: {err}"}
            if not res.get("ok"):
                self._set_install("erreur", f"changement de langue : {res.get('error')}")
                _LOGGER.warning("Changement de langue refusé : %s", res.get("error"))
                self._lg_local_ts = 0.0
                self._statut_langue(lg, "erreur")
                await self._aligner_langue(str(self.package.get("lang_applied") or ""))
                return
            self._set_install("redémarrage en cours", f"langue : {lg}")
            self._statut_langue(lg, "redémarrage")
            await self._noms_registre()   # les noms du registre passent tout de suite dans la nouvelle langue (le tableau de bord les affiche)
            await self._langue_profils(lg)
        await self._informer_hub()
        await asyncio.sleep(45)   # le tableau de bord de la nouvelle langue arrive avant le redémarrage
        await self.hass.services.async_call("homeassistant", "restart", blocking=False)

    async def _attendre_maj(self, eid: str) -> None:
        """Firmware d'un appareil (Shelly, ESPHome...) : l'appareil redémarre et HA ne met à jour la version installée qu'après coup.
        On attend (au plus MAJ_ATTENTE s) que l'entité ne propose plus de mise à jour, en la rafraîchissant de temps en temps, avant de rapporter le résultat au hub."""
        fin = time.monotonic() + MAJ_ATTENTE
        dernier = 0.0
        while time.monotonic() < fin:
            st = self.hass.states.get(eid)
            if st is None or st.state != "on":
                return
            if time.monotonic() - dernier >= 45:
                dernier = time.monotonic()
                try:
                    await self.hass.services.async_call("homeassistant", "update_entity", {"entity_id": eid}, blocking=True)
                except Exception:  # noqa: BLE001 - simple rafraîchissement
                    pass
            await asyncio.sleep(5)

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
                    refuse = False
                    try:
                        await self.hass.services.async_call(
                            "update", "install", {"entity_id": eid, "backup": bool(cmd.get("backup"))}, blocking=True)
                    except Exception as err:  # noqa: BLE001 - le résultat est rapporté au hub
                        refuse = True
                        _LOGGER.warning("Installation de %s refusée : %s", eid, err)
                    if not refuse:
                        await self._attendre_maj(eid)
                    after = self.hass.states.get(eid)
                    self.results = (self.results + [{"id": cid, "ok": not (after and after.state == "on")}])[-3:]
                    await self._save()
                    await asyncio.sleep(RESULT_SETTLE)
                    await self.async_send()
                elif action in ("grant_admin", "revoke_admin"):
                    login = str(cmd.get("login") or "")
                    _LOGGER.info("Ordre reçu du hub : %s (%s)", action, login)
                    try:
                        if action == "grant_admin":
                            ok = await self._grant_admin(login, str(cmd.get("password") or ""), int(cmd.get("ttl") or 3600))
                        else:
                            ok = await self._revoke_admin(login)
                    except Exception as err:  # noqa: BLE001 - le résultat est rapporté au hub
                        _LOGGER.warning("Accès administrateur (%s) impossible : %s", action, err)
                        ok = False
                    self.results = (self.results + [{"id": cid, "ok": ok}])[-3:]
                    await self._save()
                    await self.async_send()
                elif action == "ignore_repair":
                    dom, iid = str(cmd.get("domain") or ""), str(cmd.get("issue_id") or "")
                    ok = False
                    try:
                        if ir.async_get(self.hass).async_get_issue(dom, iid) is not None:
                            ir.async_ignore_issue(self.hass, dom, iid, True)
                            ok = True
                    except Exception as err:  # noqa: BLE001 - le résultat est rapporté au hub
                        _LOGGER.warning("Correction %s/%s non ignorée : %s", dom, iid, err)
                    self.results = (self.results + [{"id": cid, "ok": ok}])[-3:]
                    await self._save()
                    await self.async_send()
                elif action == "install_package":
                    _LOGGER.info("Ordre reçu du hub : installer le package ZeloLar")
                    try:
                        res = await self.async_install_package(restart=True)
                        ok = bool(res.get("ok"))
                    except Exception as err:  # noqa: BLE001 - le résultat est rapporté au hub
                        _LOGGER.warning("Installation du package refusée : %s", err)
                        ok = False
                    if not ok:   # succès : HA redémarre, le hub le confirme avec la nouvelle empreinte du package
                        self.results = (self.results + [{"id": cid, "ok": False}])[-3:]
                        await self._save()
                        await self.async_send()
                elif action == "restart":
                    await self.hass.services.async_call("homeassistant", "restart", blocking=False)
