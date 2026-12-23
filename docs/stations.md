# Table des stations de mesure

> **Version France** — Voir le [guide actuel](france.md) pour les commandes, les sources et les règles de mise à jour. Ce document décrit la version franco-suisse initiale et ses résultats historiques.


Cette étape crée et met à jour la table `stations` de la base Neon : une ligne par station de mesure,
avec ses caractéristiques et la **ville de la météo** à laquelle elle est rattachée.
C'est cette table qui permet de relier les mesures de pollution à la météo.
Elle est assurée par le script `src/maj_stations.py`.

## Vue d'ensemble

```mermaid
flowchart LR
    Z[("S3<br/>métadonnées Zenodo")] --> R["Rattachement<br/>à la ville la plus proche"]
    V[("Neon<br/>table villes")] --> R
    R --> C["Contrôles<br/>et bilan"]
    C -->|mise à jour par clé| S[("Neon<br/>table stations")]
```

Place de la table dans la base :

```
mesures_journalieres ──(station_code)──► stations ──(ville_id)──► villes
                                             │
                                             └──(ville_id + date)──► meteo_journaliere
```

## Sources

| Source | Utilisation |
|---|---|
| `data/raw/metadata/EEA_stations_meta_table.parquet` (S3) | Métadonnées des stations : code, pays, type, zone, coordonnées. Fichier [Zenodo 17085064](https://zenodo.org/records/17085064), déposé par `extract_metadata.py` |
| Table `villes` (Neon) | Les 75 villes de la météo et leurs coordonnées, chargées par `load_meteo.py` |
| Noms des fichiers de mesures (S3) | Uniquement pour le bilan : repérer les stations mesurées qui n'ont pas de métadonnées |

## Table produite : `stations`

| Colonne | Contenu |
|---|---|
| `station_code` | Code de la station (clé primaire), ex. `FR01016`, `CH0048A`. Le même code est extrait du nom des fichiers de mesures par `filtre_pollution.py` |
| `code_pays` | FR ou CH |
| `type_station` | `background` (fond), `traffic` (trafic) ou `industrial` (industrielle) |
| `zone` | `urban`, `suburban`, `rural`… |
| `latitude`, `longitude` | Coordonnées de la station |
| `ville_id` | Ville de la météo la plus proche (clé étrangère vers `villes.ville_id`) |
| `distance_ville_km` | Distance à vol d'oiseau entre la station et cette ville |

## Règle de rattachement

Chaque station est rattachée à la **ville la plus proche** parmi les 75 villes de la météo, **quelle que soit la distance**.
La distance est enregistrée dans `distance_ville_km`.

La distance maximale acceptable (par exemple 20 km) s'applique ensuite **dans les requêtes** ou la vue SQL,
avec une condition du type `WHERE distance_ville_km <= 20`. On peut ainsi la changer sans relancer le script.

ERA5 a une résolution d'environ 25 km : au-delà d'une vingtaine de kilomètres, la météo de la ville
devient peu représentative de celle de la station.

## Écriture dans la base

L'écriture se fait par **mise à jour par clé** (`INSERT … ON CONFLICT (station_code) DO UPDATE`), en une seule transaction :
- une station nouvelle est **ajoutée** ;
- une station déjà présente est **mise à jour** ;
- **aucune station n'est supprimée** : une station fermée reste dans la table, car son historique de mesures y fait référence.

Le script peut donc être relancé sans risque. Il est à lancer une fois, puis à chaque nouvelle version du fichier des stations.

## Mode d'emploi

**Prérequis** : la table `villes` existe dans Neon (lancer `load_meteo.py` avant), et le `.env` contient les accès S3 et `DATABASE_URL`.

Depuis la racine du repo :

```bash
python src/maj_stations.py --dry-run   # calcul, contrôles et bilan, SANS écrire dans la base
python src/maj_stations.py             # calcul, contrôles, bilan et écriture
```

## Résultat du premier lancement (27.11.2026)

| Élément | Résultat |
|---|---|
| Stations dans le fichier Zenodo | 6 937 (toute l'Europe) |
| Stations françaises et suisses | 841, toutes avec des coordonnées |
| Stations à moins de 20 km d'une ville de la météo | 490 |
| Types de station | 540 de fond, 184 de trafic, 117 industrielles |
| Stations ayant des fichiers de mesures NO₂ ou O₃ dans S3 | 763 |
| Écrites dans la table `stations` | 841 |

Les 78 stations sans fichier de mesures mesurent probablement d'autres polluants. Elles sont gardées dans la table, sans conséquence.

## Vérifier le contenu de la base

```sql
-- Nombre de stations, et nombre à moins de 20 km d'une ville
SELECT COUNT(*), COUNT(*) FILTER (WHERE distance_ville_km <= 20) FROM stations;

-- Stations rattachées à Genève, de la plus proche à la plus éloignée
SELECT s.station_code, s.type_station, s.zone, s.distance_ville_km
FROM stations s
JOIN villes v ON v.ville_id = s.ville_id
WHERE v.ville_id = 6
ORDER BY s.distance_ville_km;
```

## Limites connues

- **Stations mesurées sans métadonnées** : 18 stations ont des fichiers de mesures dans S3 mais sont absentes du fichier Zenodo,
  qui est figé et couvre les stations actives entre 2015 et 2023. Elles n'ont donc pas de coordonnées :
  leurs mesures ne peuvent être rattachées ni à une ville, ni à la météo.
  - 14 apparaissent dans les données vérifiées : FR03044, FR18058, FR21041, FR21042, FR23252, FR31057, FR31067,
    FR31069, FR37041, FR37095, FR41073, FR47157, FR50227, FR50232 ;
  - 4 apparaissent seulement dans les données non vérifiées de 2026 : FR25500, FR35031, FR47131, FR50064.
    Ce sont probablement des stations ouvertes après 2023.
  - Dans Neon, 17 de ces 18 stations ont des mesures (vérifié le 01.12.2026). FR25500 n'en a aucune,
    probablement parce qu'aucun de ses jours n'a passé le filtre de `filtre_pollution.py`.
  - **Fichier des stations figé** : une station ouverte après 2023 n'y figurera jamais. Il faudrait une autre source
  de métadonnées (par exemple le service de l'EEA, indisponible lors de la mise en place) pour les intégrer.
- **Distance à vol d'oiseau** : le rattachement ne tient compte ni du relief ni des vallées. Une station en altitude
  peut être rattachée à une ville de plaine proche, dont la météo est différente.

## Fichiers

| Fichier | Rôle |
|---|---|
| `src/maj_stations.py` | Lecture des métadonnées, rattachement, contrôles, bilan et écriture de la table `stations` |
| `src/db_utils.py` | Connexion à la base |
| `src/s3_utils.py` | Lecture dans S3 |
