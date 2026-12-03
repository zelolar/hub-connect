"""Profils : table de correspondance entre les capteurs d'une installation et les blocs du hub.

Le connecteur public ne contient aucun profil propre à une maison. Les capteurs de chaque installation se décrivent
dans la table personnalisée des réglages (voir README) ; le seul profil intégré est « none » (envoi de base).
"""
from __future__ import annotations

# Appareils à ne pas signaler comme « hors ligne » (téléviseurs, écrans, flux…), cherchés dans le nom de l'appareil.
DEFAULT_NAME_IGNORE = r"tv|t[ée]l[ée]|monitor|streaming|roku|chromecast"

PROFILES: dict[str, dict] = {
    "none": {"label": "Envoi de base", "backup": ["sensor.backup_last_successful_automatic_backup"], "map": {}},
}
