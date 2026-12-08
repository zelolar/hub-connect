# ZeloLar Hub Connect

Intégration Home Assistant qui envoie l'état d'une installation au hub de supervision ZeloLar et exécute ses ordres de mise à jour. Elle remplace le paquet YAML `hub_supervision.yaml` (capteur REST, `input_text` de l'adresse et du jeton, automatisation des ordres).

## Ce qu'elle envoie (toutes les 5 minutes)

- versions de HA, de l'OS et du Supervisor, mises à jour disponibles ;
- appareils entièrement hors ligne (les entités isolées, `browser_mod`, `mobile_app`, `music_assistant` et les téléviseurs sont ignorés) ;
- âge de la dernière sauvegarde, heure de démarrage de HA ;
- les corrections ouvertes de HA (Réglages > Corrections), hors celles ignorées (depuis la version 0.5.0) ;
- depuis la version 0.7.0, quand un technicien clique « Ouvrir HA » dans le hub, un compte administrateur temporaire (`zl-…`, 1 h) est créé puis supprimé automatiquement. Le connecteur interroge le hub toutes les 10 secondes pour cela ; il faut que l'interrupteur « autoriser les ordres » soit activé ;
- blocs facultatifs `host` (machine hôte), `vm`, `net` (réseau) et `pwr` (alimentation : secteur ou batterie), décrits par la table personnalisée de l'installation.

Aucun secret n'est stocké dans le dépôt : l'adresse du hub et le jeton se saisissent dans l'interface de HA.

## Ordres de mise à jour

Le hub peut demander d'installer une mise à jour ou de redémarrer HA. Le connecteur n'exécute que :

- `update.install` sur une entité `update.*` qui propose réellement une mise à jour (avec sauvegarde quand le hub la demande) ;
- `homeassistant.restart`.

L'interrupteur **Autoriser les ordres de mise à jour** est **coupé par défaut** ; coupé, aucun ordre n'est exécuté. Le résultat de chaque installation est renvoyé au hub dès qu'elle est terminée.

## Installation

Le dépôt est public. Dans HA : Marketplace (HACS) > Dépôts personnalisés > `https://github.com/zelolar/hub-connect`, catégorie Intégration, puis *Télécharger* et redémarrer HA.

Sans Marketplace : copier le dossier `custom_components/zelolar_hub/` dans `config/custom_components/`, puis redémarrer HA.

Ensuite : Réglages > Appareils et services > Ajouter une intégration > **ZeloLar Hub Connect**. Saisir l'adresse du hub (`https://…/api/heartbeat.php`) et le jeton de l'installation. Le connecteur envoie un premier message pour vérifier le jeton.

Pour changer l'adresse du hub plus tard (ou le jeton) sans recréer l'intégration : Réglages > Appareils et services > ZeloLar Hub Connect > menu ⋮ > **Reconfigurer** (depuis la version 0.3.0).

Au premier démarrage, le premier envoi a lieu 60 secondes après le démarrage de HA.

## Table personnalisée

Sans réglage, le connecteur n'envoie que l'état de base (versions, mises à jour, appareils hors ligne, sauvegarde). Pour remonter la machine hôte, la VM et le réseau, le champ **Table personnalisée (JSON)** des réglages décrit les capteurs de l'installation. Une valeur `null` retire un champ.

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
- **`pwr`** : `grid` (1 = secteur présent, 0 = sur batterie/onduleur), `bat` (% de batterie), `aut` (autonomie en minutes). Le hub ne supervise pas le fournisseur d'électricité : pendant une coupure (et 20 min après), il n'alerte pas sur les appareils hors ligne et suspend les mises à jour et redémarrages. Exemple : `"pwr": {"grid": {"entity": "sensor.ups_status", "as": "bool", "true": ["ol", "ol chrg"]}, "bat": "sensor.ups_battery"}`

## Développement

Les tests de lecture des capteurs ne demandent pas Home Assistant :

```
python3 -m unittest tests/test_mapping.py
```

## Versions

Numérotation `X.Y.Z` : le numéro est dans `manifest.json` (et `CONNECTOR_VERSION` dans `const.py`, identique).
Pour publier : changer ces deux numéros et valider sur `main`. GitHub crée alors seul la version `vX.Y.Z`
(zip et notes) et le Marketplace propose la mise à jour sous ce numéro.

## Package d'installation (service `zelolar_hub.telecharger_package`)

Le service télécharge depuis le hub (`/api/package.php`, jeton de l'installation) le package choisi d'après les packs achetés par le client, vérifie sa somme de contrôle
et le dépose dans `/config/zelolar_package/<nom>/` (CHECKLIST.md, config, vues). **Rien n'est activé** : l'installateur relit la checklist puis copie à la main.
Le résultat (nom, modules, date) apparaît dans les attributs du capteur « Dernier envoi » (`package`). Chemins hors dossier, liens et zip trop gros sont refusés.


## Activer le tableau de bord ZeloLar (service explicite)

Après `zelolar_hub.telecharger_package`, l'action `zelolar_hub.activer_dashboard` copie `dashboard_zelolar.yaml` du package dans `/config` et le déclare dans
`configuration.yaml` (sauvegarde `configuration.yaml.zelolar.bak`). Elle ne s'exécute **jamais toute seule** et ne modifie rien si `configuration.yaml` contient déjà
`lovelace:` (le bloc est alors à ajouter à la main). Redémarrer Home Assistant ensuite.

## Installer le package (service explicite, ou bouton « Installer le package ZeloLar »)

Quand le hub a un package pour cette installation (déposé automatiquement dans `/config/zelolar_package/`), l'action `zelolar_hub.installer_package`
(`confirmer: true` obligatoire, `redemarrer: true` pour redémarrer ensuite) ou le bouton de l'appareil « ZeloLar Hub Connect » met le package en service :

- **sans package pour l'installation, rien ne se passe** (le bouton est indisponible, le service refuse) ;
- **rien n'est écrasé qui n'appartienne pas au package** : un fichier existant est remplacé seulement s'il est resté identique à ce que le connecteur a installé la fois
  précédente (`/config/zelolar_package/installed.json`) ; sinon il est laissé tel quel et listé dans `conflits`. `maison.yaml` et `whatsapp_users.json` ne sont jamais remplacés ;
- les intégrations `pyscript` et `alert2` sont téléchargées depuis GitHub si elles manquent ;
- les `!secret` manquants sont ajoutés avec une valeur à renseigner (un code PIN reçoit une valeur aléatoire) ;
- `configuration.yaml` est complété (`packages`, `pyscript`, tableau de bord) seulement si c'est sans ambiguïté ; s'il contient déjà un bloc `homeassistant:` sans les packages,
  l'installation s'arrête **avant** toute copie ;
- tout ce qui est touché est sauvegardé dans `/config/zelolar_backup/<date>/` ; la configuration est ensuite validée et, si elle est invalide, **tout est remis comme avant**.

Le résultat (fichiers installés, conflits, secrets à renseigner, dossier de sauvegarde) est renvoyé par le service ; un redémarrage de Home Assistant active le package.
