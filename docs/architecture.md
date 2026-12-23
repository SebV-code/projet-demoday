# Architecture et choix techniques

```mermaid
flowchart TD
    E["EEA E1a / E2a"] --> X["extract_eea.py"]
    M["ERA5 / Earth Engine"] --> Y["extract_meteo.py"]
    Z["Zenodo"] --> K["extract_metadata.py"]
    X --> S[("AWS S3 — fichiers bruts")]
    Y --> S
    K --> S
    S --> F["filtre_pollution.py"]
    S --> L["load_meteo.py"]
    S --> T["maj_stations.py"]
    F --> N[("Neon — PostgreSQL")]
    L --> N
    T --> N
    N --> P["Power BI — import"]
    N --> W["Notebooks machine learning"]
    W --> J["Modèles Joblib"]
    J --> A["FastAPI"]
    N --> A
    CS["Cloud Scheduler"] --> CR["Cloud Run Job / pipeline.py"]
    CR -. orchestre .-> X
    CR -. orchestre .-> Y
    CR -. orchestre .-> F
    CR -. orchestre .-> L
    CR --> LOG["Cloud Logging / Monitoring"]
```

Les flèches représentent des dépendances de données et de déclenchement, pas des exécutions parallèles. `src/pipeline.py` tente les deux extractions avant les deux chargements. Les stations sont entretenues manuellement. Le rafraîchissement Power BI et l'entraînement des modèles ne font pas partie du job hebdomadaire.

| Couche | Choix | Pourquoi |
|---|---|---|
| Stockage brut | S3 | Réutiliser les fichiers sources, distinguer extraction et chargement |
| ETL | Python, pandas, pyarrow | Scripts lisibles, exécutables indépendamment, sans framework d'orchestration supplémentaire |
| Base relationnelle | Neon PostgreSQL | Clés, contraintes, jointures ville–station–jour |
| Déploiement ETL | Cloud Run Job + Cloud Scheduler | Exécution à la demande et hebdomadaire sans serveur permanent à administrer |
| Visualisation | Power BI | Analyse interactive des données importées |
| Modèles et service | XGBoost, FastAPI | Comparaison avec les références simples ; formulaire et prédiction par ville |
| Exploitation | Cloud Logging, Cloud Monitoring | Bilan de chaque étape, diagnostic et alerte même quand Neon est indisponible |

## Organisation du dépôt

- `src/` : configuration commune, accès S3/Neon, scripts ETL, initialisation SQL et orchestration.
- `sql/schema.sql` : source unique de la structure PostgreSQL.
- `deploy/` : Dockerfile du pipeline et commandes Google Cloud.
- `api/` et Dockerfile à la racine : service de prédiction, indépendant de l'ETL.
- `models/` : notebooks, métriques et modèles sérialisés.
- `dashboard/powerbi/` : projet Power BI.
- `tests/` : tests de développement conservés localement (ignorés par Git).

## Environnements Python et accès

Les deux Dockerfiles ciblent Python 3.14. Chaque image installe uniquement ses dépendances : `deploy/requirements.txt` pour l'ETL, `api/requirements_api.txt` pour l'API. Le fichier racine `requirements.txt` inclut les deux listes et les outils nécessaires aux notebooks et aux tests.

Les versions Joblib, scikit-learn et XGBoost sont figées sur les versions validées par un test local des modèles. Les autres dépendances restent dans des plages compatibles ; il ne s'agit pas d'un verrouillage complet des environnements. La nouvelle image Linux du pipeline doit être reconstruite et validée via Cloud Run.

Configuration par variables d'environnement ; aucun secret dans GitHub. Les tâches Cloud Run utilisent Secret Manager et un compte de service Earth Engine attaché. L'API ne reçoit que son accès PostgreSQL pour les routes ville ; privilégier un rôle SQL de lecture dédié.

Voir [pipelines et commandes](pipeline.md), [schéma SQL](base_de_donnees.md) et [exploitation GCP](cloud_run.md).
