"""Profils : table de correspondance entre les capteurs d'une installation et les blocs du hub.

Le connecteur public ne contient aucun profil propre à une maison. Les capteurs de chaque installation se décrivent
dans la table personnalisée des réglages (voir README) ; le seul profil intégré est « none » (envoi de base).
"""
from __future__ import annotations

# Appareils à ne pas signaler comme « hors ligne » (téléviseurs, écrans, flux…), cherchés dans le nom de l'appareil.
DEFAULT_NAME_IGNORE = r"tv|t[ée]l[ée]|monitor|streaming|roku|chromecast"

# Table par défaut : lit les pointeurs du socle ZeloLar (input_text.entity_*). Sans pointeur rempli, le champ n'est pas envoyé.
# Une table personnalisée remplace ces champs un par un.
DEFAULT_MAP = {
    "host": {
        "n": {"const": "Serveur"},
        "cpu": {"ptr": "input_text.entity_cpu", "round": 0},
        "ram": {"ptr": "input_text.entity_ram", "round": 0},
        "disk": {"ptr": "input_text.entity_disk_used", "round": 0},
        "temp": {"ptr": "input_text.entity_mini_pc_temp_cpu", "round": 0},
    },
    "net": {
        "wan": {"ptr": "input_text.entity_internet", "as": "bool"},
        "gw": {"ptr": "input_text.entity_router", "as": "bool"},
        "ip": {"ptr": "input_text.entity_wan_ip_publico", "as": "str"},
        "lat": {"ptr": "input_text.entity_speedtest_ping", "round": 0},
        "sp_down": {"ptr": "input_text.entity_speedtest_down", "round": 0},
        "sp_up": {"ptr": "input_text.entity_speedtest_up", "round": 0},
    },
    "pwr": {      # onduleur (NUT) : secteur = état « OL… », batterie en %, autonomie en minutes
        "grid": {"ptr": "input_text.entity_ups_status", "as": "bool", "true": ["ol", "ol chrg", "ol boost", "ol trim", "ol dischrg", "ol chrg lb", "online"]},
        "bat": {"ptr": "input_text.entity_ups_battery", "round": 0},
        "aut": {"ptr": "input_text.entity_ups_runtime", "scale": 0.0166667, "round": 0},
    },
}

PROFILES: dict[str, dict] = {
    "none": {"label": "Envoi de base", "backup": ["sensor.backup_last_successful_automatic_backup"], "map": DEFAULT_MAP},
}
