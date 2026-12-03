# ZeloLar Hub Connect

Intégration Home Assistant qui envoie l'état d'une installation au hub de supervision ZeloLar et exécute ses ordres de mise à jour. Elle remplace le paquet YAML `hub_supervision.yaml` (capteur REST, `input_text` de l'adresse et du jeton, automatisation des ordres).

## Ce qu'elle envoie (toutes les 5 minutes)

- versions de HA, de l'OS et du Supervisor, mises à jour disponibles ;
- appareils entièrement hors ligne (les entités isolées, `browser_mod`, `mobile_app`, `music_assistant` et les téléviseurs sont ignorés) ;
- âge de la dernière sauvegarde, heure de démarrage de HA ;
- blocs facultatifs `host` (machine hôte), `vm` et `net` (réseau), lus selon le profil choisi.

Aucun secret n'est stocké dans le dépôt : l'adresse du hub et le jeton se saisissent dans l'interface de HA.

## Ordres de mise à jour

Le hub peut demander d'installer une mise à jour ou de redémarrer HA. Le connecteur n'exécute que :

- `update.install` sur une entité `update.*` qui propose réellement une mise à jour (avec sauvegarde quand le hub la demande) ;
- `homeassistant.restart`.

L'interrupteur **Autoriser les ordres de mise à jour** est **coupé par défaut** ; coupé, aucun ordre n'est exécuté. Le résultat de chaque installation est renvoyé au hub dès qu'elle est terminée.

## Installation

Le dépôt est public. Dans HA : Marketplace (HACS) > Dépôts personnalisés > `https://github.com/zelolar/hub-connect`, catégorie Intégration, puis *Télécharger* et redémarrer HA.

Sans Marketplace : copier le dossier `custom_components/zelolar_hub/` dans `config/custom_components/`, puis redémarrer HA.

Ensuite : Réglages > Appareils et services > Ajouter une intégration > **ZeloLar Hub Connect**. Saisir l'adresse du hub (`https://…/api/heartbeat.php`), le jeton de l'installation et le profil. Le connecteur envoie un premier message pour vérifier le jeton.

Au premier démarrage, le premier envoi a lieu 60 secondes après le démarrage de HA.

## Profils

| Profil | Pour quoi |
|---|---|
| `none` | rien (envoi de base uniquement) |
| `minipc_hyperv` | mini PC Windows avec VM Hyper-V, routeur UDR7 et modem ZTE (Casa Mar e Sol) |
| `proxmox` | nœud Proxmox avec VM Home Assistant et routeur ASUS AX7501 (HA d'Aaron) |

## Table personnalisée

Dans les réglages du connecteur, le champ **Table personnalisée (JSON)** surcharge le profil champ par champ. Une valeur `null` retire le champ.

```json
{
  "host": {
    "n": {"const": "Serveur"},
    "cpu": "sensor.mon_serveur_cpu",
    "temp": null
  },
  "net": {
    "lat": {"entity": "sensor.ping_google", "round": 0}
  }
}
```

Une spec peut être :

| Forme | Résultat |
|---|---|
| `"sensor.x"` | nombre (état du capteur) |
| `{"const": "texte"}` | texte fixe |
| `{"entity": "sensor.x", "scale": 1024, "round": 0}` | nombre multiplié, arrondi à N décimales |
| `{"entity": "sensor.x", "attr": "a", "path": [0, "k"]}` | valeur d'un attribut, éventuellement imbriquée |
| `{"entity": "sensor.x", "as": "str"}` | texte |
| `{"entity": "sensor.x", "as": "bool", "true": ["ligado"]}` | 1 ou 0 (défaut : on, ligado, connected, true, home, running) |
| `{"sum": ["sensor.a", "sensor.b"]}` | somme |
| `{"count": [...]}` / `{"count_on": [...]}` | nombre d'entités / nombre à l'état `on` |
| `{"since": "sensor.debut"}` | heures écoulées depuis une date |

Champs reconnus par le hub :

- **`host`** : `n`, `st`, `cpu`, `ram`, `ram_gb`, `ram_tot_gb`, `disk`, `temp`, `ct`, `up_h`, `upd`
- **`vm`** : `n`, `st`, `cpu`, `ram_mb`, `ram_tot_mb`, `disk_gb`, `up_h`
- **`net`** : `wan`, `gw`, `ip`, `lat`, `loss`, `drops`, `down`, `up`, `sp_down`, `sp_up`, `dev_on`, `dev_tot`, `dev_n`

## Migration depuis le paquet YAML

1. Installer et configurer le connecteur (la première version tourne en parallèle du paquet, sans conflit : le hub garde le dernier message reçu).
2. Comparer l'affichage dans le hub pendant quelques heures.
3. Supprimer `packages/…/hub_supervision.yaml` (REST, `input_datetime`, `input_text`, `input_boolean`, deux automatisations), puis recharger. L'interrupteur du connecteur remplace `input_boolean.hub_supervision_ordres`.

Pendant la migration, garder un seul des deux ordres actifs : l'interrupteur du connecteur ou l'ancien `input_boolean`, pas les deux, pour éviter une double exécution.

## Développement

Les tests de lecture des capteurs ne demandent pas Home Assistant :

```
python3 -m unittest tests/test_mapping.py
```

## Versions

Numérotation `X.Y.Z` : le numéro est dans `manifest.json` (et `CONNECTOR_VERSION` dans `const.py`, identique).
Pour publier : changer ces deux numéros et valider sur `main`. GitHub crée alors seul la version `vX.Y.Z`
(zip et notes) et le Marketplace propose la mise à jour sous ce numéro.
