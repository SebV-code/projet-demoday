# Extraction quotidienne automatique (GitHub Actions)

Chaque jour, GitHub lance automatiquement l'extraction des nouvelles données
et leur chargement dans la base Neon. Le workflow est décrit dans
`.github/workflows/extraction_quotidienne.yml`.

## Fonctionnement

```mermaid
flowchart LR
    subgraph pollution["Tâche Pollution (EEA)"]
        A1["extract_eea.py&nbsp;&nbsp;<br/>EEA → S3"] --> A2["filtre_pollution.py&nbsp;&nbsp;<br/>(mode quotidien)&nbsp;&nbsp;<br/>S3 → Neon"]
    end
    subgraph meteo["Tâche Météo (ERA5)"]
        B1["extract_meteo.py&nbsp;&nbsp;<br/>Earth Engine → S3&nbsp;&nbsp;"] --> B2["load_meteo.py&nbsp;&nbsp;<br/>S3 → Neon"]
    end
```

- **Quand** : chaque jour à 5 h 17 UTC (6 h 17 à Genève en hiver, 7 h 17 en été).
  La minute pile est évitée : GitHub y retarde, voire saute, les lancements programmés.
- **Deux tâches indépendantes**, lancées en parallèle : si l'une échoue, l'autre continue.
- **En cas d'échec d'une extraction** (fichier ou mois impossible à récupérer après 3 tentatives),
  le script se termine en erreur : GitHub arrête la tâche **avant** le chargement, et la base
  garde les données de la veille. Le lancement suivant retente automatiquement.
- **Durée** (premier lancement, 02.12.2026) : environ 20 minutes pour la pollution,
  5 minutes pour la météo.

| Tâche | Ce qui est mis à jour chaque jour |
|---|---|
| Pollution | Les fichiers E2a français sont actualisés. Les mesures disponibles des sept derniers jours sont insérées ou corrigées sans suppression. |
| Météo | Le mois en cours (et un mois terminé resté incomplet) est réextrait, puis seuls les relevés nouveaux ou corrigés sont écrits dans `meteo_journaliere` |

Les données sont à jour jusqu'à la veille pour la pollution, et jusqu'à J-5 environ
pour la météo (délai de publication d'ERA5).

## Lancer le workflow à la main

Onglet **Actions** du dépôt → **Extraction quotidienne** → **Run workflow**.
Le journal de chaque étape s'affiche en direct en cliquant sur la tâche.

## Accès utilisés (secrets GitHub)

Les accès sont enregistrés dans les secrets du dépôt
(**Settings → Secrets and variables → Actions**) et remplacent le fichier `.env`.
Leurs valeurs ne sont jamais visibles, ni dans GitHub ni dans les journaux.

| Secret | Contenu |
|---|---|
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Clé de l'utilisateur AWS `github-actions-projet` (groupe `projet-air-meteo` : lecture et écriture dans le bucket, sans suppression) |
| `AWS_DEFAULT_REGION`, `S3_BUCKET` | `eu-west-3`, `air-meteo-jedha-nd` |
| `DATABASE_URL` | Adresse de la base Neon |
| `GEE_PROJECT` | Projet Google Cloud `air-meteo-515813` |
| `GEE_SERVICE_ACCOUNT_KEY` | Clé JSON du compte de service `github-actions-meteo` (rôles : lecteur de ressources Earth Engine, consommateur Service Usage) |

En local, `GEE_SERVICE_ACCOUNT_KEY` reste vide : les scripts utilisent
l'authentification `ee.Authenticate` faite une fois sur la machine
(voir `connecter_earth_engine()` dans `src/extract_meteo.py`).

## Ce qui n'est pas automatisé

- **Les métadonnées des stations** (`extract_metadata.py`) et la table `stations`
  (`maj_stations.py`) : la version du fichier Zenodo est figée, les relancer chaque jour
  ne changerait rien. Les mesures d'un nouveau capteur sont chargées malgré tout
  (pas de clé étrangère entre mesures et stations), mais ne sont rattachées à aucune ville.
- Pour passer à une nouvelle version Zenodo : changer `ZENODO_RECORD` dans
  `extract_metadata.py`, puis lancer `extract_metadata.py` et `maj_stations.py`.
  **Attention** : `extract_metadata.py` ne fait rien si le fichier existe déjà dans S3
  (même nom pour toutes les versions) ; il faut donc d'abord supprimer l'ancien fichier de S3.

## Limites connues

- **Extraction EEA séquentielle** : les 711 fichiers E2a sont téléchargés un par un
  (environ 15 minutes pour 114 Mo). Des téléchargements en parallèle réduiraient
  fortement cette durée.
- **Branche par défaut** : GitHub ne lance un workflow programmé que depuis la branche
  par défaut (`main`).
- **Python 3.10** : la bibliothèque Google affiche un avertissement (fin des mises à jour
  pour Python 3.10). Sans effet aujourd'hui ; passer à Python 3.11 le ferait disparaître.
- **Adresses de téléchargement EEA** : le script télécharge les adresses renvoyées par l'API de l'EEA
  sans vérifier le serveur. Risque faible (API officielle, en https) ; une liste de serveurs
  autorisés serait une amélioration possible.

## Après le projet

Révoquer les accès créés pour l'automatisation :
- Google Cloud : supprimer la clé (ou le compte de service `github-actions-meteo`) ;
- AWS : désactiver puis supprimer la clé de l'utilisateur `github-actions-projet` ;
- Neon : changer le mot de passe de la base ;
- GitHub : supprimer les 7 secrets, ou désactiver le workflow.