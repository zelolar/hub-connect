"""Profils prêts à l'emploi : table de correspondance entre les capteurs d'une installation et les blocs du hub.

Les identifiants d'entités ci-dessous sont ceux des installations existantes. Pour une autre maison, choisir
« none » et décrire ses capteurs dans la table personnalisée (voir README), ou ajouter un profil ici.
"""
from __future__ import annotations

# Appareils à ne pas signaler comme « hors ligne » (téléviseurs, écrans, flux…), cherchés dans le nom de l'appareil.
DEFAULT_NAME_IGNORE = r"tv|t[ée]l[ée]|samsung|monitor|43pus|nokia|streaming|roku"

_AP = ["binary_sensor.rede_udr7_online", "binary_sensor.rede_ap_casa2_online",
       "binary_sensor.rede_ap_jardim_online", "binary_sensor.rede_ap_piscina_online"]

PROFILES: dict[str, dict] = {
    "none": {"label": "Aucune information de machine ni de réseau", "backup": ["sensor.backup_last_successful_automatic_backup"], "map": {}},

    # Mini PC Windows avec VM Hyper-V, routeur UDR7 et modem ZTE (Casa Mar e Sol)
    "minipc_hyperv": {
        "label": "Mini PC avec VM Hyper-V",
        "backup": ["sensor.backup_last_successful_automatic_backup", "sensor.backup_gdrive_ultimo"],
        "map": {
            "host": {
                "n": {"const": "Mini PC"},
                "cpu": "sensor.mini_pc_uso_cpu",
                "ram": {"entity": "sensor.mini_pc_uso_ram", "round": 0},
                "ram_gb": "sensor.mini_pc_ram_usada",
                "ram_tot_gb": {"sum": ["sensor.mini_pc_ram_usada", "sensor.mini_pc_ram_disponivel"]},
                "disk": {"entity": "sensor.mini_pc_espaco_usado_ssd", "round": 0},
                "temp": {"entity": "sensor.mini_pc_temperatura_cpu", "round": 0},
                "ct": {"entity": "sensor.minipc_docker", "round": 0},
            },
            "vm": {
                "n": {"const": "Home Assistant"},
                "st": {"entity": "sensor.minipc_vms", "attr": "vms", "path": [0, "etat"], "as": "str"},
                "cpu": "sensor.minipc_vm_home_assistant_cpu",
                "ram_mb": {"entity": "sensor.home_assistant_ram_utilizada_vm", "round": 0},
                "ram_tot_mb": {"entity": "sensor.minipc_vm_home_assistant_ram", "round": 0},
                "disk_gb": {"entity": "sensor.minipc_vm_home_assistant_vhd", "round": 0},
                "up_h": {"since": "sensor.minipc_vm_home_assistant_inicio"},
            },
            "net": {
                "wan": {"entity": "sensor.rede_wan", "as": "bool", "true": ["ligado"]},
                "gw": {"entity": "binary_sensor.rede_udr7_online", "as": "bool"},
                "ip": {"entity": "sensor.zte_wan_ip", "as": "str"},
                "lat": {"entity": "sensor.vdi_8_8_8_8_round_trip_time_average", "round": 0},
                "loss": "sensor.8_8_8_8_perda_de_pacotes",
                "drops": {"entity": "sensor.casa_1_8_8_8_8_internet_quedas_30_min", "round": 0},
                "down": {"entity": "sensor.rede_wan_download", "round": 2},
                "up": {"entity": "sensor.rede_wan_upload", "round": 2},
                "dev_on": {"count_on": _AP},
                "dev_tot": {"count": _AP},
                "dev_n": {"const": "Bornes Wi-Fi"},
            },
        },
    },

    # Nœud Proxmox avec VM Home Assistant et routeur ASUS AX7501 (HA d'Aaron)
    "proxmox": {
        "label": "Serveur Proxmox",
        "backup": ["sensor.proxmox_derniere_sauvegarde", "sensor.backup_last_successful_automatic_backup"],
        "map": {
            "host": {
                "n": {"const": "Proxmox"},
                "st": {"entity": "sensor.1_node_pve_etat_du_noeud", "as": "str"},
                "cpu": "sensor.1_node_pve_utilisation_cpu",
                "ram": {"entity": "sensor.1_node_pve_utilisation_memoire", "round": 0},
                "disk": {"entity": "sensor.1_node_pve_utilisation_systeme_de_fichiers_racine", "round": 0},
                "temp": {"entity": "sensor.1_node_pve_temperature_cpu", "round": 0},
                "upd": {"entity": "sensor.1_node_pve_mises_a_jour_du_noeud", "round": 0},
            },
            "vm": {
                "n": {"const": "Home Assistant (101)"},
                "st": {"entity": "sensor.4_vm_home_assistant_101_etat", "as": "str"},
                "cpu": "sensor.4_vm_home_assistant_101_utilisation_cpu",
                "ram_mb": {"entity": "sensor.4_vm_home_assistant_101_ram_utilisee", "scale": 1024, "round": 0},
                "ram_tot_mb": {"entity": "sensor.4_vm_home_assistant_101_ram_totale", "scale": 1024, "round": 0},
                "disk_gb": {"entity": "sensor.4_vm_home_assistant_101_disque_total", "round": 0},
                "up_h": "sensor.4_vm_home_assistant_101_temps_de_fonctionnement",
            },
            "net": {
                "wan": {"entity": "binary_sensor.ax7501_b1_etat_du_reseau_etendu_wan", "as": "bool"},
                "ip": {"entity": "sensor.ax7501_b1_ip_externe", "as": "str"},
                "lat": {"entity": "sensor.8_8_8_8_temps_d_aller_retour_moyen", "round": 0},
                "down": {"entity": "sensor.ax7501_b1_vitesse_de_telechargement", "scale": 0.008192, "round": 2},
                "up": {"entity": "sensor.ax7501_b1_vitesse_de_telechargement_montant", "scale": 0.008192, "round": 2},
                "sp_down": {"entity": "sensor.ookla_speedtest_download", "round": 0},
                "sp_up": {"entity": "sensor.ookla_speedtest_upload", "round": 0},
            },
        },
    },
}
