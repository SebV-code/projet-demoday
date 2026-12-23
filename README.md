# Pollution & Météo : quand le temps qu'il fait décide de l'air qu'on respire

Projet de fin d'étude de la formation Jedha Fullstack : Construire un pipeline de données alimentant un dashboard<br>

# Problématique
Le pipeline actuel étudie la France à partir de 66 villes météo.
Le projet Jedha initial incluait aussi la Suisse. Les archives et les modèles entraînés sont conservés.

[Passage au périmètre France et première exécution](docs/france.md)

Quels sont les effets de la méteo sur la pollution de l’air dans les grandes villes ?<br>

<p align="center">
  <img src="docs/images/image.png" alt="Schéma pollution" width="200">
</p><br>

# Collaborateurs :
Narimane Chettouh<br>
Nicolas Donnier<br>
Pacôme Blanco<br>
Sébastien Vatinel<br>


# Source de données
- Données sur la qualité de l'air (NO₂, O₃) :
    [Agence Européenne de l'Environnement](https://eeadmz1-downloads-webapp.azurewebsites.net/)
- Données météorologiques :
    [Modèle météorologie Era5](https://cds.climate.copernicus.eu/datasets/reanalysis-era5-single-levels?tab=overview), récupérées via [Google Earth Engine](https://developers.google.com/earth-engine/datasets/catalog/ECMWF_ERA5_HOURLY)
- Métadonnées des stations de mesure :
    [Zenodo – EEA Air Quality In-Situ Measurement Station Data](https://zenodo.org/records/17085064)

NB: Toutes les sources de données utilisées pour ce projet sont sous licence CC-BY-4.0


# Pollution et santé publique 
Recommandations pour les seuils de vigilance par l'OMS (WHO 2021 global air quality guidelines ): 
- [Ozone O3](https://www.eea.europa.eu/en/analysis/publications/air-quality-status-report-2026/ozone-o3) : 100 µg/m³ (moyenne glissante sur 8h)
- [Dioxyde d'azote NO2](https://www.eea.europa.eu/en/analysis/publications/air-quality-status-report-2026/nitrogen-dioxide-no2) : 25 µg/m³ (moyenne journalière)


# Documentation
- [Extraction des données](docs/extraction.md) : sources, mode d'emploi des scripts, limites connues
- [Dictionnaire de données ERA5](docs/dictionnaire_donnees_era5.md)
- [Dictionnaire de données EEA](docs/dictionnaire_donnees_eea.md)
- [Traitement de la pollution](docs/filtre_pollution.md) : nettoyage des mesures EEA, moyennes journalières, maximum sur 8 h de l'O3 et chargement dans la base
- [Chargement de la météo](docs/chargement_meteo.md) : nettoyage, contrôles et chargement dans la base
- [Table des stations](docs/stations.md) : rattachement des stations aux villes de la météo
- [Schéma de la base de données](docs/schema_bdd.md) : tables, liens et reconstruction de la base
- [Structure SQL de la base](sql/schema.sql) : création des 4 tables (clés et contrôles)
- [API de prédiction de la pollution](docs/readme_api.md) : Utilisation des modèles entrainés via FastAPI
- [Automatisation et supervision sur Google Cloud](docs/cloud_run.md) — architecture ETL, Cloud Run Jobs, Cloud Scheduler, déclenchement manuel, journaux et reprise après incident
- [Maintenance des stations et historique de l'automatisation](docs/automatisation.md)
    
<p align="center">
<img src="docs/images/image-1.png" alt="Schéma pollution" width="400">
</p><br>