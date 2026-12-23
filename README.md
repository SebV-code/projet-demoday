# Pollution & météo — Qualité de l'air en France

Projet de fin d'études Jedha Fullstack. **Comment les conditions météorologiques contribuent-elles à expliquer les concentrations de NO₂ et d'O₃ ?**

Chaîne de données de bout en bout : collecte, stockage des sources, traitement incrémental, base PostgreSQL, visualisation Power BI et API de prédiction.

- **Périmètre actif :** France, 66 villes météo, séries journalières depuis 2013 selon la disponibilité des sources.
- **Polluants :** dioxyde d'azote (NO₂) et ozone (O₃).
- **Actualisation :** chaque lundi à 6 h (heure de Paris), ou à la demande via Google Cloud Run.
- **Traçabilité :** logs centralisés et alertes email avec Cloud Monitoring.

## Architecture

```mermaid
flowchart LR
    EEA["EEA — pollution"] --> S3[("AWS S3")]
    ERA["ERA5 / Earth Engine"] --> S3
    Z["Zenodo — stations"] --> S3
    S3 --> ETL["Python — traitement ETL"]
    ETL --> N[("Neon / PostgreSQL")]
    N --> PBI["Power BI"]
    N --> ML["Entraînement XGBoost"]
    ML --> API["FastAPI"]
    N --> API
    C["Cloud Scheduler / Cloud Run"] -. orchestre .-> ETL
```

[Architecture et choix techniques](docs/architecture.md) · [Pipeline ETL](docs/pipeline.md) · [Guide Cloud Run](docs/cloud_run.md)

## Sources

| Source | Données |
|---|---|
| [Agence européenne pour l'environnement](https://eeadmz1-downloads-webapp.azurewebsites.net/) | NO₂ et O₃ horaires, données vérifiées E1a et provisoires E2a |
| [ERA5 via Google Earth Engine](https://developers.google.com/earth-engine/datasets/catalog/ECMWF_ERA5_HOURLY) | Variables météo journalières par ville |
| [Zenodo — EEA Air Quality In-Situ Measurement Station Data](https://zenodo.org/records/17085064) | Métadonnées et coordonnées des stations |

Références d'interprétation des indicateurs de pollution : [NO₂ (EEA)](https://www.eea.europa.eu/en/analysis/publications/air-quality-status-report-2026/nitrogen-dioxide-no2) et [O₃ (EEA)](https://www.eea.europa.eu/en/analysis/publications/air-quality-status-report-2026/ozone-o3). Consulter les conditions d'utilisation des différents producteurs de données.

## Résultats machine learning

Deux modèles XGBoost ont été entraînés sur les données historiques **France et Suisse** (2013–2024) et testés sur 2025. Les modèles historiques sont conservés ; l'API et les actualisations actuelles sont limitées à la France.

| Polluant | MAE (µg/m³) | R² |
|---|---:|---:|
| NO₂ – moyenne quotidienne | 3,474 | 0,807 |
| O₃ – maximum journalier des moyennes sur 8 h | 7,694 | 0,863 |

Source : [résultats du modèle](models/resultats.csv). Ces scores ne sont pas une réévaluation France seule ni la validation d'une prévision future ; les modèles utilisent notamment la météo du jour et la pollution de la veille. [Méthode et limites](docs/machine_learning.md).

## Dashboard et API

![Capture du projet](docs/images/image-1.png)

Le projet Power BI est situé dans `dashboard/powerbi/`. L'API propose un formulaire de prédiction et la prédiction agrégée par ville, sur dates et données disponibles.

[Documentation API](docs/api.md) · [Modèle relationnel](docs/base_de_donnees.md)

## Lancement local

Prérequis : Python 3.14, accès aux services et fichier `.env` local configuré depuis `.env.example`. Ne jamais committer les secrets.

```powershell
python -m pip install -r requirements.txt
python src/check_connexions.py
python src/init_db.py
```

L'initialisation SQL est nécessaire uniquement pour une nouvelle base ou une table manquante. Elle ne modifie pas les données existantes. Voir le [guide du pipeline](docs/pipeline.md) pour le premier chargement et le [déploiement Cloud Run](docs/cloud_run.md) pour l'exploitation automatisée.

Pour actualiser immédiatement le job Cloud Run installé :

```powershell
python deploy/gcp.py lancer
```

## Documentation

| Sujet | Guide |
|---|---|
| Architecture et choix techniques | [architecture.md](docs/architecture.md) |
| Extraction, nettoyage, chargement, maintenance des stations | [pipeline.md](docs/pipeline.md) |
| Schéma SQL et initialisation | [base_de_donnees.md](docs/base_de_donnees.md) |
| Entraînement, métriques et limites | [machine_learning.md](docs/machine_learning.md) |
| FastAPI, commandes et contrats | [api.md](docs/api.md) |
| Déploiement, logs et reprise après incident | [cloud_run.md](docs/cloud_run.md) |
| Variables | [EEA](docs/dictionnaire_donnees_eea.md) · [ERA5](docs/dictionnaire_donnees_era5.md) |

## Équipe du projet Jedha

Narimane Chettouh · Nicolas Donnier · Pacôme Blanco · Sébastien Vatinel

Le périmètre initial incluait la Suisse. Les archives, modèles et versions précédentes restent conservés ; cette évolution vers la France et une orchestration cloud est documentée dans l'historique Git.
