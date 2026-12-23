# Automatisation et maintenance des données

Depuis le 23 décembre 2026, l'actualisation de la pollution et de la météo en France est orchestrée par Google Cloud Scheduler et Cloud Run Jobs. Consulter le [guide de déploiement et d'exploitation](cloud_run.md) pour les commandes, les horaires, les contrôles de qualité, la supervision, les journaux et les accès.

## Origine de la migration

Le projet Jedha utilisait initialement GitHub Actions avec une programmation quotidienne. Les heures de déclenchement pouvaient être décalées de plusieurs heures. L’ancien workflow **Extraction quotidienne** a été désactivé sur GitHub puis son fichier a été retiré de la branche `dev`. Son historique de versions reste disponible dans Git. Cloud Scheduler est désormais le seul déclencheur automatique. Ne pas réactiver l'ancien workflow sur une autre branche.

## Métadonnées des stations

Ces deux opérations restent manuelles car la version des métadonnées Zenodo change rarement.

- `src/extract_metadata.py` récupère le fichier de métadonnées des stations.
- `src/maj_stations.py` synchronise la table `stations` et rattache les stations aux villes françaises.

Les mesures d'une station absente du référentiel peuvent être chargées, mais restent sans rattachement à une ville. Lors d'une nouvelle publication Zenodo, adapter la référence `ZENODO_RECORD` et contrôler le fichier existant dans S3 avant son remplacement. Conserver une copie de la version précédente pour permettre une restauration. Voir aussi la [documentation des stations](stations.md).

Les anciens secrets GitHub ne sont plus nécessaires à l'exécution Cloud Run. Avant de les révoquer ou de supprimer d'anciennes clés, vérifier qu'aucun autre service ne les utilise.
