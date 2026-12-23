# Automatisation du pipeline France sur Google Cloud

## 1. Architecture

Le projet `demoday-air-meteo`, dans la région européenne `europe-west1` (Belgique), utilise un seul job Cloud Run : `pollution-meteo`. Cloud Scheduler le déclenche **chaque lundi à 6 h (Europe/Paris)**. Il reste possible de lancer le même traitement à la demande, sans modifier la règle de planification.

```mermaid
flowchart TD
    A["Cloud Scheduler — lundi 6 h"] --> C["Cloud Run Job : pollution-meteo"]
    B["Lancement manuel"] --> C
    C --> D["EEA — extract_eea.py"]
    D --> E["ERA5 — extract_meteo.py"]
    D --> S[("AWS S3 — données brutes")]
    E --> S
    E --> F["Connexion Neon / verrou SQL"]
    S --> F
    F --> G["filtre_pollution.py"]
    F --> H["load_meteo.py"]
    G --> N[("Neon — données journalières")]
    H --> N
    C --> L["Cloud Logging"]
    A --> L
    L --> M["Cloud Monitoring — alerte email"]
```

Le script `src/pipeline.py` pilote les quatre étapes. Les deux extractions sont tentées avant toute connexion SQL, y compris si la première extraction échoue. Chaque chargement est ensuite tenté si son extraction a réussi. Le second chargement reste possible si le premier échoue. Les chargements sont séquentiels ; le schéma représente leurs dépendances logiques. Une indisponibilité de Neon ne bloque donc pas les publications dans S3. Un échec entraîne un code de sortie non nul et des bilans explicites, sans annuler les étapes déjà réussies.

### Actualisation incrémentale

| Étape | Stratégie |
|---|---|
| Pollution vers S3 | Archives E1a présentes conservées ; requêtes HTTP conditionnelles sur E2a avec ETag du fournisseur, puis comparaison SHA-256 si un fichier est téléchargé. Envoi uniquement des contenus nouveaux ou modifiés. |
| Météo vers S3 | Mois terminés contrôlés et réutilisés ; mois courant publié jusqu'au dernier jour complet disponible pour les 66 villes françaises. Les données ERA5 peuvent avoir plusieurs jours de retard. |
| Pollution vers Neon | Recherche des dates absentes depuis 2013 jusqu'à hier. Rattrapage automatique depuis E2a, puis E1a pour les dates anciennes non couvertes. Pas de fenêtre glissante de sept jours. La présence d'une date ne garantit pas la couverture de chaque capteur et les journées déjà présentes ne sont pas systématiquement corrigées. |
| Météo vers Neon | Comparaison des ETag S3 avec `suivi_meteo_s3`. Seuls les CSV nouveaux ou modifiés sont chargés après contrôle. Données et suivi sont validés dans la même transaction, sans vider la table météo. |

Le pipeline couvre la France. Les historiques existants de la Suisse ne sont pas supprimés. Les métadonnées des stations sont maintenues séparément à la demande ([maintenance](pipeline.md#7-stations-de-mesure-maintenance-manuelle)).

## 2. Déploiement initial

Sur le poste de travail, à la racine du dépôt, avec l'environnement Python du projet actif et Google Cloud CLI installé. La suite de tests est conservée localement dans `tests/` (ignorée par Git) ; lancer la commande de tests si ce dossier local est disponible :

```powershell
gcloud auth login
python deploy/gcp.py verifier
python src/init_db.py
python -m unittest discover -s tests
python deploy/gcp.py installer
```

Exécuter séparément et lire les retours. L'initialisation SQL est une opération d'installation sur la base choisie ; les actualisations ne créent plus les tables. Le conteneur utilise Python 3.14 comme l'API. Le projet GCP doit être enregistré pour Earth Engine avec une facturation active. Le compte Google actif doit avoir les droits nécessaires sur les API, Artifact Registry, Cloud Build, IAM, Cloud Run, Scheduler, Secret Manager et Monitoring. Le compte de construction doit pouvoir lire les sources, écrire ses logs et publier dans Artifact Registry. Un échec doit être corrigé sur la ressource concernée.

`installer` active les API, construit l'image Docker, configure les comptes de service, les secrets et les alertes, puis lance une vraie actualisation de test. L'image est versionnée dans Artifact Registry. Le contexte de construction contient une liste explicite de fichiers utiles, et jamais le `.env` ni le dépôt Git. Le Dockerfile de FastAPI reste séparé. Si le test échoue, les ressources déjà créées restent en place.

### Accès et sécurité

- `demoday-execution` lit les trois secrets AWS et Neon via Secret Manager et accède à Earth Engine avec son identité attachée (aucune clé Google JSON).
- `demoday-horloge` déclenche le job Cloud Run via OAuth avec le rôle Run Invoker sur ce job.
- `DATABASE_URL` (connexion Neon directe, sans pooler), `AWS_ACCESS_KEY_ID` et `AWS_SECRET_ACCESS_KEY` sont transmis à Secret Manager par entrée standard. Le bucket S3 et la région AWS sont des paramètres non secrets lus dans le `.env` local. `GEE_PROJECT` doit correspondre au projet GCP.
- Préférer un accès AWS dédié au bucket et un compte SQL aux droits nécessaires au pipeline. Ne jamais publier les secrets sur GitHub ou dans les logs.
- Une installation réutilise les versions de secrets existantes. Pour les remplacer explicitement : `python deploy/gcp.py installer --rotation`.

## 3. Planification et lancement à la demande

```powershell
python deploy/gcp.py planifier
```

Le déclencheur doit apparaître actif dans [Cloud Scheduler](https://console.cloud.google.com/cloudscheduler?project=demoday-air-meteo). Expression cron : `0 6 * * 1`, fuseau Europe/Paris. La cible est l'API Cloud Run, méthode POST et OAuth avec le compte de service dédié. Trois nouvelles tentatives sont configurées en cas d'erreur de déclenchement, avec un délai de 120 à 600 secondes. Cloud Run n'effectue pas de nouvelle tentative automatique du traitement lui-même. Une réponse HTTP réussie du déclencheur ne prouve pas la réussite de l'ETL.

Vérifier idéalement le traitement bout en bout avant d'activer la planification. Elle peut rester active durant un incident Neon afin de continuer à alimenter S3. GitHub Actions n'est plus utilisé pour la planification. L'ancien workflow a été désactivé et retiré du dépôt ; il reste dans l'historique Git.

Pour actualiser immédiatement :

```powershell
python deploy/gcp.py lancer
```

L'option `tester` est un alias de `lancer`. La commande attend la fin de l'exécution Cloud Run et indique son résultat ; elle ne se contente pas de simuler le traitement. Le bouton Exécuter de [Cloud Run](https://console.cloud.google.com/run/jobs?project=demoday-air-meteo) est également disponible.

Ne pas lancer deux actualisations en parallèle : le verrou PostgreSQL protège les chargements, mais pas les extractions S3.

### Mettre à jour le code

```powershell
python deploy/gcp.py maj
python deploy/gcp.py lancer
```

`maj` reconstruit l'image et met à jour le job installé sans recréer ses secrets, comptes et règles de planification. Un push GitHub ne déploie pas automatiquement une image. Le rafraîchissement du modèle Power BI en mode Import reste séparé.

## 4. Journaux, contrôle et alertes

Dans [Cloud Run](https://console.cloud.google.com/run/jobs?project=demoday-air-meteo), sélectionner le job et son exécution. Depuis PowerShell :

```powershell
gcloud run jobs executions list --job=pollution-meteo --region=europe-west1 --project=demoday-air-meteo --limit=5
```

Dans [Logs Explorer](https://console.cloud.google.com/logs/query?project=demoday-air-meteo), filtrer les bilans :

```
resource.type="cloud_run_job"
resource.labels.job_name="pollution-meteo"
(jsonPayload.message="Bilan" OR jsonPayload.message="Actualisation terminee")
```

Chaque bilan JSON indique l'identifiant d'exécution, la phase (extraction ou chargement), la chaîne (pollution ou météo), le statut, et, selon l'étape, le nombre de fichiers, les lignes traitées, la durée, la dernière date ou la catégorie d'erreur. Le bilan global présente les quatre résultats. Le nombre de lignes traitées n'est pas nécessairement le nombre de nouvelles insertions.

Cloud Logging est l'unique historique des traitements. La table Neon `historique_actualisations`, utilisée dans la première version du pipeline, n'est plus créée ni alimentée. Cette décision évite des écritures auxiliaires et permet de consulter les résultats même lorsque Neon est indisponible. Une éventuelle table préexistante et ses anciennes lignes sont conservées.

Les contrôles après chargement identifient les lacunes du calendrier depuis 2013, les jours météo avec une couverture différente des 66 villes et les retards de publication supérieurs à 2 jours (pollution) ou 14 jours (météo). Un avertissement de qualité est journalisé sans faire échouer le job. Un arrêt brutal est visible via l'état de l'exécution Cloud Run et ses derniers logs.

### Alerte email

La règle Cloud Monitoring **DemoDay - échec ou données à vérifier** réunit dans une seule politique les erreurs de Cloud Scheduler pour `pollution-meteo`, les erreurs Cloud Run pour le même job et ses avertissements de qualité (bilans WARNING). Le canal de notification DemoDay utilise l'adresse du compte Google actif lors de la configuration. Les notifications ont un intervalle minimum d'une heure et l'incident se ferme automatiquement après 24 h sans nouvelle occurrence. Le canal peut nécessiter une confirmation par email.

```powershell
python deploy/gcp.py alertes
```

Consulter [Monitoring](https://console.cloud.google.com/monitoring/alerting?project=demoday-air-meteo). Si l'alerte concerne le déclenchement, vérifier [Cloud Scheduler](https://console.cloud.google.com/cloudscheduler?project=demoday-air-meteo) et ses logs ; si elle concerne le traitement, ouvrir l'exécution Cloud Run correspondante.

Il n'y a pas de surveillance quotidienne de Neon : l'ancien déclencheur `pollution-surveillance` a été mis en pause et n'est plus créé par le script de déploiement. L'ancien job et son compte de service restent présents mais ne sont pas lancés automatiquement. L'ancien script `src/surveillance.py`, qui dépendait de la table d'historique, a été retiré du dépôt. Ce choix KISS évite un second traitement. En contrepartie, l'absence totale d'un déclenchement qui ne produit aucun log d'erreur ne déclenchera pas d'alerte : vérifier la dernière exécution attendue le lundi.

## 5. État de validation au 23 décembre 2026

- Image construite, job principal déployé, déclencheur hebdomadaire actif ; première occurrence prévue le **28 décembre 2026 à 6 h** (Paris).
- Test Cloud Run `pollution-meteo-85fdl` : les deux extractions S3 ont réussi (EEA et ERA5). ERA5 comportait 792 relevés pour 66 villes jusqu'au 12 décembre inclus.
- Les deux chargements Neon ont échoué, le quota mensuel de transfert du compte Neon étant épuisé. Le résultat global est donc en échec. La validation complète dans le cloud reste à effectuer après réinitialisation du quota début janvier 2027 ; relancer `python deploy/gcp.py lancer` et vérifier les quatre bilans dans Cloud Logging.
- La règle d'alerte a été enregistrée et le canal email configuré. La réception effective d'une notification avec la nouvelle règle et la première exécution programmée restent à confirmer.

## 6. Coûts et arrêt

Les offres gratuites ont des plafonds. Une facturation GCP active et une alerte budgétaire ne garantissent pas un coût nul ; le budget n'est pas un plafond bloquant. Contrôler également le stockage des images et secrets, les journaux, les transferts AWS S3 et Neon. Pour suspendre les actualisations régulières, mettre le déclencheur `pollution-meteo` en pause dans Cloud Scheduler, sans supprimer les données. Des coûts de stockage résiduels restent possibles.

Documentation officielle :

- [Cloud Scheduler : fonctionnement (livraison au moins une fois)](https://cloud.google.com/scheduler/docs/overview)
- [Cloud Scheduler : tentatives en cas d'échec](https://cloud.google.com/scheduler/docs/configuring/retry-jobs)
- [Cloud Scheduler : journaux](https://cloud.google.com/scheduler/docs/viewing-logs)
- [Cloud Run Jobs : exécution](https://cloud.google.com/run/docs/execute/jobs)
- [GitHub Actions : événement schedule et limites de déclenchement](https://docs.github.com/en/actions/using-workflows/events-that-trigger-workflows#schedule)
