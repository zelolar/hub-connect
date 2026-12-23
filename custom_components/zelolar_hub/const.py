"""Constantes de ZeloLar Hub Connect."""
from __future__ import annotations

DOMAIN = "zelolar_hub"
CONNECTOR_VERSION = "0.9.68"   # à garder identique à manifest.json

CONF_URL = "url"
CONF_TOKEN = "token"
CONF_PROFILE = "profile"
CONF_MAPPING = "mapping"          # table personnalisée (JSON), surcharge le profil
CONF_NAME_IGNORE = "name_ignore"  # expression régulière : appareils à ne pas signaler hors ligne
CONF_BACKUP = "backup_entities"   # capteurs de date de sauvegarde (séparés par des virgules)

DEFAULT_URL = "https://hub.zelolar.app/api/heartbeat.php"
DEFAULT_PROFILE = "none"
SEND_INTERVAL = 300        # secondes entre deux envois
POLL_INTERVAL = 10        # secondes entre deux interrogations légères (accès administrateur demandé depuis le hub)
SMOKE_DELAY = 780         # secondes après le démarrage : test automatique du package installé (modules chargés, diagnostic prêt)
START_DELAY = 60           # secondes d'attente après le démarrage de HA avant le premier envoi
MAJ_ATTENTE = 420         # secondes d'attente max qu'une mise à jour d'appareil (firmware) apparaisse installée avant de rapporter un échec
RESULT_SETTLE = 25         # secondes entre la fin d'une installation et l'envoi du résultat
MAX_COMMANDS = 3

SIGNAL_UPDATE = f"{DOMAIN}_update"
IGNORED_PLATFORMS = {"browser_mod", "mobile_app", "music_assistant", "cert_expiry"}
